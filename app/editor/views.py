import unicodedata
from collections import defaultdict

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_not_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Prefetch, Q, prefetch_related_objects
from django.db.models.functions import Length
from django.http import HttpResponse, HttpResponseBadRequest, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.utils.safestring import mark_safe
from django.utils.translation import gettext as _
from django.views.decorators.http import (
    require_GET,
    require_http_methods,
    require_POST,
)

from lex.concerns import CONCERN_MODELS
from lex.models import (
    Relation,
    RelationType,
    Sense,
    SenseExample,
    Synset,
    SynsetExample,
    Word,
    Wordnet,
)

from .filters import (
    MIN_CONTAINS_SEARCH_LENGTH,
    AssignmentFilter,
    SynsetFilter,
    make_search_qs,
)
from .forms import DefinitionForm, NewSynsetForm, SenseExampleForm
from .models import Assignment

# Number of results shown in the word and synset search dropdowns
SEARCH_RESULTS_LIMIT = 6


@login_not_required
def about(request):
    return render(request, "editor/about.html")


@login_not_required
def front_page(request):
    return render(request, "editor/front_page.html")


def _guess_source_synset(synset):
    # Only an exact match
    if synset.princeton_id:
        source_synset = (
            Synset.objects.select_related("pos", "wordnet__language")
            .filter(
                princeton_id=synset.princeton_id,
                wordnet_id=settings.SOURCE_WORDNET_ID,  # TODO: make source wordnet configurable
            )
            .exclude(pk=synset.pk)
            .first()
        )
    else:
        source_synset = None
    return source_synset


def _save_updated_synset(synset, updated_fields=None):
    updated_fields = [] if not updated_fields else updated_fields
    if synset.status != Synset.Status.DRAFT:
        synset.status = Synset.Status.DRAFT
        updated_fields.append("status")
    synset.save(update_fields=updated_fields)


def _open_assignments(synset):
    """The synset's open assignments, with their users. One query.

    Each one's `target_synset` is `synset` itself, not a copy fetched from the
    database. So after a view changes the synset's status, `goal_reached()` goes by the
    new status, without another query.
    """
    return list(
        synset.target_assignments.filter(done_at__isnull=True).select_related("user")
    )


def _lock(synset):
    """Look up the synset's lock: its current open assignment, or None.

    An open assignment is the lock, which locks the synset to its user until they
    mark it done. If the synset has both an open "complete" and an open "review"
    assignment, the "complete" one is the lock: a review assigned up front waits
    until the completing is done.
    """
    return _lock_among(_open_assignments(synset))


def _lock_among(open_assignments):
    """Return which of a synset's open assignments is its lock, or None if none.

    The rule for `_lock()`, for assignments already fetched, e.g. prefetched for a
    whole page of synsets.
    """
    # The constraints allow at most one open assignment per goal
    by_goal = {assignment.goal: assignment for assignment in open_assignments}
    return by_goal.get(Assignment.Goal.TO_COMPLETE) or by_goal.get(
        Assignment.Goal.TO_REVIEW
    )


def _can_edit(user, lock):
    """Return whether the user may change a synset with this lock (from `_lock()`).

    It takes the lock, not the synset, so that the synset page, which needs the lock
    for its notice anyway, doesn't fetch it twice. Permissions that depend on the
    synset (e.g. who may edit which wordnet) will require us to change this to
    `_can_edit(user, synset, lock)`.
    """
    # Admin users can edit a locked synset, for exceptions
    return lock is None or lock.user_id == user.pk or user.is_staff


def _check_can_edit(user, synset):
    """Return the synset's lock, or raise PermissionDenied if the user may not edit it.

    The page hides the controls on a synset the user may not change, so this is the
    backstop: a page left open while the synset was assigned, or a hand-made request.
    """
    lock = _lock(synset)
    if not _can_edit(user, lock):
        raise PermissionDenied
    return lock


def _add_assignment_step(request, response, lock):
    """Add the next step of the user's own assignment, as an out-of-band swap.

    For responses to a change that may have changed the synset's status: Mark as done
    is shown only while the synset has the status the assignment needs. Adds nothing
    unless the synset is locked to this user, as then the page shows no next step.
    """
    if lock is not None and lock.user_id == request.user.pk:
        response.write(
            render_to_string(
                "editor/snippets/_assignment_step.html",
                {"assignment": lock, "oob": True},
                request,
            )
        )


def _render_with_summary(request, template, context, senses=None):
    """render(), plus the synset's heading, title and status as out-of-band swaps.

    After `template`, the response has the synset's heading, tab title and status, so
    that those parts of the page stay up to date. HTMX replaces the matching elements
    wherever they are on the page. Views that change a synset's content respond with
    this. If the user has an assignment on the synset, its next step is updated too.

    `context` needs the `synset` and its `lock` (from `_check_can_edit()`).

    The heading lists the synset's words. A view that has just rendered the senses
    passes them in, which saves querying them again.
    """
    response = render(request, template, context)
    synset = context["synset"]
    if senses is None:
        senses = synset.sense_set.select_related("word").order_by("word__text")
    summary_context = {"synset": synset, "senses": senses}
    response.write(
        render_to_string(
            "editor/snippets/_synset_summary_oob.html", summary_context, request
        )
    )
    _add_assignment_step(request, response, context["lock"])
    return response


def _examples_prefetch(lookup="senseexample_set"):
    # Examples with empty text are left over from the old tool; treat them as missing.
    # Alphabetical, by the database's collation; pk only breaks ties between duplicates.
    return Prefetch(
        lookup,
        queryset=SenseExample.objects.exclude(text="").order_by("text", "pk"),
    )


def _senses(synset):
    return (
        synset.sense_set.select_related("word__pos")
        .prefetch_related(_examples_prefetch())
        .order_by("word__text")
    )


WORD_TEXT_MAX_LENGTH = Word._meta.get_field("text").max_length


def _word_too_long_error():
    """The error for word text over the length limit; the search and add views share it."""
    return _("A word can’t be longer than %(max)d characters.") % {
        "max": WORD_TEXT_MAX_LENGTH
    }


def _normalise_word_text(text):
    """Compose characters (NFC) and tidy whitespace, changing nothing else.

    NFC makes, e.g., an e followed by a combining acute accent into one é, so the same
    word typed in different ways is stored and matched the same way. Whitespace: the
    ends are stripped and inner runs become one space.
    """
    return " ".join(unicodedata.normalize("NFC", text).split())


def _pos_not_allowed_error(synset):
    """The error for creating a word in a synset whose POS new words can't have."""
    return _(
        "New words can’t be added to a synset with part of speech “%(pos)s”. "
        "Change its part of speech in the “danger zone” below if you have permission "
        "to edit this synset."
    ) % {"pos": synset.pos}


def _find_or_create_word(text, synset):
    """Return (word, None) for the text in the synset's language and POS, or (None, error)."""
    if not synset.pos.allowed:
        return None, _pos_not_allowed_error(synset)
    text = _normalise_word_text(text)
    if not text:
        return None, _("A word can’t be empty.")
    if len(text) > WORD_TEXT_MAX_LENGTH:
        return None, _word_too_long_error()
    # With get_or_create, someone creating the same word at the same moment just means
    # that this request links to their word.
    word, _created = Word.objects.get_or_create(
        text=text, language_id=synset.wordnet.language_id, pos_id=synset.pos_id
    )
    return word, None


def _word_mismatch_error(word, synset):
    """Return why this existing word can't be linked to the synset, or None if it can."""
    if word.language_id != synset.wordnet.language_id:
        return _("The word and synset belong to different languages.")
    if word.pos_id != synset.pos_id:
        return _("The word and synset have different parts-of-speech.")
    return None


def _synset_examples(synset):
    # No new synset examples are added. Princeton's are kept for historical reasons;
    # the other languages' are to be converted into sense examples, each linked to the
    # right word. Those with empty text are left over from the old tool, so they're
    # left out.
    return synset.synsetexample_set.exclude(text="").order_by("text", "pk")


WORK_LIST_PAGE_SIZE = 20


def _display_name(user):
    """The user's full name, or else their username."""
    return user.get_full_name() or user.username


def _with_query(path, params):
    """The path with the parameters as its query string, if there are any."""
    return f"{path}?{params.urlencode()}" if params else path


@require_GET
def work_list(request):
    """The user's own assignments, in two tabs: open work, and what they've done.

    The tab is a URL parameter, so each tab is its own page, with its own pagination,
    and the filters apply to the tab that is showing.
    """
    show_done = request.GET.get("tab") == "done"
    assignments = Assignment.objects.filter(
        user=request.user, done_at__isnull=not show_done
    ).select_related("target_synset", "source_synset", "target_wordnet")
    if show_done:
        # The most recently done first
        assignments = assignments.order_by("-done_at", "-pk")
    else:
        # The soonest due first, then work without a due date. Among the same due
        # date, the work that has waited longest first.
        assignments = assignments.order_by(
            F("due_date").asc(nulls_last=True), "created_at", "pk"
        )
        # Each row's synset with its open assignments (and their users), to work out
        # its lock below. One query for the whole page.
        open_assignments = Assignment.objects.filter(
            done_at__isnull=True
        ).select_related("user")
        assignments = assignments.prefetch_related(
            Prefetch(
                "target_synset__target_assignments",
                queryset=open_assignments,
                to_attr="open_assignments",
            )
        )
        # For comparison, the same without the extra query: a correlated subquery,
        # which the database runs for each row of the main query. It saves one query
        # per page, but repeats in SQL the lock rule of `_lock()` (the "complete"
        # assignment first) and the templates' display name rule
        # (`get_full_name|default:username`), which could then drift apart.
        # `waiting_for` would be the name, not the user.
        #
        #     completers = (
        #         Assignment.objects.filter(
        #             target_synset=OuterRef("target_synset"),
        #             goal=Assignment.Goal.TO_COMPLETE,
        #             done_at__isnull=True,
        #         )
        #         .exclude(pk=OuterRef("pk"))
        #         .annotate(
        #             name=Coalesce(
        #                 NullIf(
        #                     Trim(
        #                         Concat(
        #                             "user__first_name", Value(" "), "user__last_name"
        #                         )
        #                     ),
        #                     Value(""),
        #                 ),
        #                 "user__username",
        #             )
        #         )
        #     )
        #     assignments = assignments.annotate(
        #         waiting_for=Subquery(completers.values("name")[:1])
        #     )
    f = AssignmentFilter(request.GET, queryset=assignments)
    page_obj = Paginator(f.qs, WORK_LIST_PAGE_SIZE).get_page(request.GET.get("page"))
    if not show_done:
        for assignment in page_obj:
            synset = assignment.target_synset
            lock = _lock_among(synset.open_assignments) if synset else None
            # A review assigned up front waits while the synset is locked to
            # someone else, who is still completing it: the row says who
            waiting = lock is not None and lock != assignment
            assignment.waiting_for = lock.user if waiting else None

    # For the pagination's links, which add the page number
    url_params = request.GET.copy()
    url_params.pop("page", None)
    # The tabs keep the filters, and start from the first page
    filter_params = url_params.copy()
    filter_params.pop("tab", None)
    done_params = filter_params.copy()
    done_params["tab"] = "done"
    context = {
        "filter": f,
        "page_obj": page_obj,
        "show_done": show_done,
        "url_params": url_params.urlencode(),
        "todo_url": _with_query(request.path, filter_params),
        "done_url": _with_query(request.path, done_params),
    }
    return render(request, "editor/work_list.html", context)


def _redirect_back(request, refused=False):
    """Redirect to the page the form names in `next`, or else the Work list.

    A form can name another page for when its request is refused, in
    `next_if_refused`, e.g. the page where the user can fix what was wrong.
    """
    url = request.POST.get("next")
    if refused:
        url = request.POST.get("next_if_refused", url)
    # Only a page on this site, so the link can't send the user elsewhere
    if not url_has_allowed_host_and_scheme(
        url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        url = reverse("editor:work_list")
    return redirect(url)


def _status_badge_in_text(status):
    """A `Synset.Status` as a badge, as in the Work list's rows, for use in a sentence."""
    badge = render_to_string(
        "editor/snippets/_status_badge.html",
        # The class centres the badge's text on the sentence's
        {"badge_status": status, "badge_class": "badge-in-text"},
    )
    # Without the template's line breaks, which would show as spaces, e.g. before a
    # full stop
    return mark_safe(badge.strip())


def _goal_not_reached_message(assignment):
    """Say which status the synset has, and which it needs before it can be done."""
    synset = assignment.target_synset
    # The values are escaped (format_html, templates); the text is the translation's
    return mark_safe(
        _(
            "Assignment not marked as done. The synset %(synset)s is %(status)s. "
            "Set it to %(goal_status)s before marking the assignment as done."
        )
        % {
            "synset": format_html("<q>{}</q>", synset),
            "status": _status_badge_in_text(Synset.Status(synset.status)),
            "goal_status": _status_badge_in_text(assignment.goal_status()),
        }
    )


@require_POST
def mark_assignment_done(request, pk):
    """Mark one of the user's open assignments as done.

    The synset is then no longer locked to the user. If a review of it was assigned
    up front, the reviewer can now start.

    Refused, with a message that says why, in three cases:
    - the assignment isn't one of the user's open assignments (any more);
    - the synset's status hasn't reached the assignment's goal yet;
    - the assignment is a review, and someone else hasn't marked their assignment to
      complete the synset as done yet.
    The Work list and the synset page show Mark as done only when none applies, so a
    refusal means the user's page was out of date.
    """
    assignment = (
        Assignment.objects.select_related("target_synset")
        .filter(
            pk=pk,
            user=request.user,
            done_at__isnull=True,
            # A copy not created yet has no synset to reach the goal. The Work list
            # shows Create copy for it instead, so only a hand-made request gets here
            target_synset__isnull=False,
        )
        .first()
    )
    if assignment is None:
        # Already done (e.g. in another tab), reassigned or deleted in the admin, or
        # someone else's. The same message for all, so it tells nobody about other
        # people's assignments
        messages.warning(
            request,
            _("Assignment not marked as done. It’s no longer open on your Work list."),
        )
        return _redirect_back(request, refused=True)
    synset = assignment.target_synset
    if not assignment.goal_reached():
        messages.warning(request, _goal_not_reached_message(assignment))
        return _redirect_back(request, refused=True)
    lock = _lock(synset)
    if lock != assignment:
        # `assignment` is a review, and `lock` is someone else's assignment to
        # complete the synset, which they haven't marked as done yet. `lock` is
        # never None here: `assignment` is itself open, so `_lock()` finds one.
        messages.warning(
            request,
            _(
                "Assignment not marked as done. %(name)s is still working on “%(synset)s”."
            )
            % {"name": _display_name(lock.user), "synset": synset},
        )
        return _redirect_back(request, refused=True)
    assignment.done_at = timezone.now()
    assignment.save(update_fields=["done_at"])
    messages.success(
        request,
        _("Assignment marked as done. “%(synset)s” has moved to your Done tab.")
        % {"synset": synset},
    )
    return _redirect_back(request)


@require_http_methods(["GET", "POST"])
def new_synset(request):
    """Show the form for a new synset, or create the synset as a stub and open it."""
    if request.method == "POST":
        form = NewSynsetForm(request.POST)
        if form.is_valid():
            # The rest is left empty, for the linguist to fill in on the synset's page
            synset = Synset.objects.create(
                wordnet=form.cleaned_data["wordnet"],
                pos=form.cleaned_data["pos"],
                status=Synset.Status.STUB,
            )
            return redirect(synset)
    else:
        # Prefilled from the browse page's filters. A value that isn't one of the
        # choices (e.g. the source wordnet) selects nothing.
        form = NewSynsetForm(
            initial={
                "wordnet": request.GET.get("wordnet"),
                "pos": request.GET.get("pos"),
            }
        )
    return render(request, "editor/new_synset.html", {"form": form})


def _new_synset_url(request):
    """The new synset page's URL, prefilled with the browse filters where it can be.

    A wordnet or POS is filled in when exactly one is ticked. With more than one, the
    user chooses on the new synset page.
    """
    params = {}
    for name in ("wordnet", "pos"):
        values = request.GET.getlist(name)
        if len(values) == 1:
            params[name] = values[0]
    url = reverse("editor:new_synset")
    return f"{url}?{urlencode(params)}" if params else url


def browse_synsets(request):
    wordnets = Wordnet.objects.all()
    context = {"wordnets": wordnets}
    synsets = (
        Synset.objects.all()
        .select_related("copied_from")
        .order_by("display_name", "pk")
    )
    f = SynsetFilter(request.GET, queryset=synsets)
    url_params = request.GET.copy()
    paginator = Paginator(f.qs, 20)
    page_number = request.GET.get("page")
    url_params.pop("page", None)
    page_obj = paginator.get_page(page_number)

    context["page_obj"] = page_obj
    context["filter"] = f
    context["q"] = f.form.cleaned_data.get("search", "").strip()
    # Short searches only match whole words (see make_search_qs)
    context["whole_words_only"] = 0 < len(context["q"]) < MIN_CONTAINS_SEARCH_LENGTH
    context["min_contains_length"] = MIN_CONTAINS_SEARCH_LENGTH
    context["url_params"] = url_params.urlencode()
    context["new_synset_url"] = _new_synset_url(request)

    return render(
        request,
        "editor/browse/synsets.html",
        context,
    )


def _build_relations(pk):
    all_relations = (
        Relation.objects.filter(Q(synset_from=pk) | Q(synset_to=pk))
        .select_related("type", "synset_to", "synset_from")
        .order_by("synset_to__display_name", "synset_from__display_name")
    )
    relations = {"outgoing": defaultdict(list), "incoming": defaultdict(list)}

    for rel in all_relations:
        type_pk = rel.type_id
        if pk == rel.synset_from_id:
            direction = "outgoing"
        else:
            direction = "incoming"
        if type_pk not in relations[direction]:
            relations[direction][type_pk] = {"relations": [], "type": rel.type}
        relations[direction][type_pk]["relations"].append(rel)
    return {direction: dict(groups) for direction, groups in relations.items()}


def _synsets_for_detail_page():
    # Synsets, with the related objects the detail page displays (part of speech,
    # wordnet and its language, and the same for the linked source synset) fetched
    # in the same query. Use it to load a synset that will be rendered on that page.
    return Synset.objects.select_related(
        "pos",
        "wordnet__language",
        "copied_from__pos",
        "copied_from__wordnet__language",
    )


def _synset_concerns(pk):
    """The QA concerns that apply to the synset. One query per concern."""
    return [
        concern
        for model in CONCERN_MODELS.values()
        for concern in model.objects.concerns()
        if concern["synsets"].filter(pk=pk).exists()
    ]


def _synset_card_context(pk=None, synset=None, **kwargs):
    if synset is None and pk is None:
        raise ValueError("Either pk or synset must be provided")
    if synset is None:
        synset = get_object_or_404(_synsets_for_detail_page(), pk=pk)
    if not pk:
        pk = synset.pk

    # Synsets in the source wordnet can't be edited here. With nothing to fix, they
    # get no QA warnings either, which saves their queries.
    readonly = synset.wordnet_id == settings.SOURCE_WORDNET_ID
    concerns = [] if readonly else _synset_concerns(pk)

    senses = _senses(synset)

    context = {
        "synset": synset,
        "senses": senses,
        "synset_examples": _synset_examples(synset),
        "relations": _build_relations(pk),
        "definition_form": DefinitionForm(initial={"definition": synset.definition}),
        "concerns": concerns,
        "readonly": readonly,
        **kwargs,
    }
    return context


def _copied_synsets(source_synset):
    """The synsets in other wordnets that were copied from a source synset."""
    # A copy is linked to its source, or, if it was migrated and never linked, has the
    # same Princeton ID: the synsets whose source card suggests this synset as the
    # source. A synset linked to another source isn't one, even with the same
    # Princeton ID.
    is_copy = Q(copied_from=source_synset)
    if source_synset.princeton_id:
        is_copy |= Q(copied_from=None, princeton_id=source_synset.princeton_id)
    return (
        Synset.objects.filter(is_copy)
        .exclude(wordnet_id=settings.SOURCE_WORDNET_ID)
        .select_related("wordnet")
        .order_by("wordnet__name", "display_name", "pk")
    )


def _copies_card_context(synset):
    """Context for the copies card, on the page of a synset in the source wordnet."""
    copies = list(_copied_synsets(synset))
    # A stub can be created in any other wordnet that doesn't have a copy yet
    stub_wordnets = (
        Wordnet.objects.exclude(pk=settings.SOURCE_WORDNET_ID)
        .exclude(pk__in={copy.wordnet_id for copy in copies})
        .order_by("name", "pk")
    )
    # The stub starts with the source's POS, which the user can change. If that
    # POS isn't allowed, nothing is preselected and the user has to choose.
    stub_form = NewSynsetForm(initial={"pos": synset.pos_id}, auto_id="stub-%s")
    stub_form.fields["wordnet"].queryset = stub_wordnets
    # Smaller dropdowns, to fit the card
    for field in stub_form.fields.values():
        field.widget.attrs["class"] = "form-select form-select-sm w-auto"
    return {
        "copies": copies,
        "stub_wordnets": list(stub_wordnets),
        "stub_form": stub_form,
    }


def _source_synset_card_context(synset):
    """Context for the source synset card: the linked source, or else a guess."""
    if synset.copied_from_id:
        source_synset = synset.copied_from
    else:
        source_synset = _guess_source_synset(synset)

    if not source_synset:
        return {"source_synset": None}
    return {
        "source_synset": source_synset,
        "senses": _senses(source_synset),
        "synset_examples": _synset_examples(source_synset),
        "relations": _build_relations(source_synset.pk),
    }


def _synset_page_context(request, **kwargs):
    """Context for the whole synset page: the synset, the card beside it, who has it.

    Takes the same arguments as `_synset_card_context()`. The card beside the synset
    gets its own dict, under `copies_card` for a synset in the source wordnet, else
    `source_card`, so that its keys can't clash with the synset's. A synset locked to
    someone else is shown read-only, with who has it.

    `assignment` is the user's own open assignment on the synset, if any. It isn't
    always the lock: a review assigned up front waits for someone else's work.
    """
    context = _synset_card_context(**kwargs)
    synset = context["synset"]
    # Synsets in the source wordnet have no source, so the page shows their copies
    # instead of the source card
    if synset.wordnet_id == settings.SOURCE_WORDNET_ID:
        context["copies_card"] = _copies_card_context(synset)
    else:
        context["source_card"] = _source_synset_card_context(synset)
    # A synset in the source wordnet is read-only anyway, so its lock doesn't matter
    open_assignments = [] if context["readonly"] else _open_assignments(synset)
    lock = _lock_among(open_assignments)
    context["lock"] = lock
    # At most one: a person gets only one assignment per synset
    context["assignment"] = next(
        (a for a in open_assignments if a.user_id == request.user.pk), None
    )
    if not _can_edit(request.user, lock):
        context["readonly"] = True
    context["change_pos_form"] = None
    if not context["readonly"] and not synset.pos.allowed:
        context["change_pos_form"] = NewSynsetForm()
    return context


def synset_detail(request, pk):
    context = _synset_page_context(request, pk=pk)
    return render(
        request,
        "editor/synset_detail.html",
        context,
    )


@require_POST
def correct_synset_pos(request, pk):
    with transaction.atomic():
        synset = get_object_or_404(Synset.objects.select_for_update(), pk=pk)
        _check_can_edit(request.user, synset)
        # Reuse allowed-POS validation; the WordNet cannot come from the client.
        form = NewSynsetForm(
            {"wordnet": synset.wordnet_id, "pos": request.POST.get("pos")}
        )
        if not form.is_valid():
            return HttpResponseBadRequest()
        if synset.pos.allowed:
            messages.warning(
                request,
                _(
                    "The part of speech has already been changed to “%(pos)s” "
                    "and cannot be edited again."
                )
                % {"pos": synset.pos},
            )
            return redirect(synset)
        synset.pos = form.cleaned_data["pos"]
        _save_updated_synset(synset, ["pos"])
    return redirect(synset)


@require_POST
def create_stub(request, pk):
    """Create a stub in another wordnet, copied from a source synset, and open it."""
    # Only a synset in the source wordnet can be copied. Anything else is a 404.
    source_synset = get_object_or_404(
        Synset, pk=pk, wordnet_id=settings.SOURCE_WORDNET_ID
    )
    # The same fields as a new synset: any wordnet but the source, and an allowed POS.
    # The page only offers valid choices, so an invalid form means a hand-made
    # request: a plain 400, without re-showing the form with its errors.
    form = NewSynsetForm(request.POST)
    if not form.is_valid():
        return HttpResponseBadRequest()
    wordnet = form.cleaned_data["wordnet"]
    pos = form.cleaned_data["pos"]

    # The page leaves out wordnets that have a copy, but one may have been made since
    # it was loaded (another person, another window). Open that one instead, if it has
    # the chosen POS.
    copies = list(_copied_synsets(source_synset).filter(wordnet=wordnet))
    same_pos_copy = next((copy for copy in copies if copy.pos_id == pos.pk), None)
    if same_pos_copy:
        return redirect(same_pos_copy)
    if copies:
        # There already exists a synset copied from source_synset, but with a
        # different POS. Only a single copy per wordnet is allowed.
        messages.warning(
            request,
            _(
                "%(wordnet)s already has a copy of this synset with another part of "
                "speech, so no stub was created. The copy is listed under “Copies in "
                "other wordnets”."
            )
            % {"wordnet": wordnet},
        )
        return redirect(source_synset)

    stub = Synset.objects.create(
        wordnet=wordnet,
        pos=pos,
        princeton_id=source_synset.princeton_id,
        copied_from=source_synset,
        status=Synset.Status.STUB,
    )
    return redirect(stub)


@require_POST
def delete_synset(request, pk):
    synset = get_object_or_404(Synset, pk=pk)
    _check_can_edit(request.user, synset)
    synset.delete()
    url = f"{reverse('editor:browse_synsets')}?wordnet={synset.wordnet_id}"
    return redirect(url)


def synset_status_htmx(request, pk):
    synset = get_object_or_404(Synset, pk=pk)
    context = {"synset": synset}
    lock = None

    if request.method == "POST":
        lock = _check_can_edit(request.user, synset)
        status = request.POST["new_status"]
        warnings = []

        if status in (
            Synset.Status.COMPLETE,
            Synset.Status.REVIEWED,
        ) and not request.POST.get("force_save"):
            prefetch_related_objects(
                [synset],
                _examples_prefetch("sense_set__senseexample_set"),
                "sense_set__word",
            )

            for sense in synset.sense_set.all():
                if len(sense.senseexample_set.all()) < 1:
                    warnings.append(
                        _('"%(word)s" has no usage example.')
                        % {"word": sense.word.text}
                    )
            if not Relation.objects.filter(
                Q(synset_from=pk) | Q(synset_to=pk)
            ).exists():
                warnings.append(_("No relations."))

            warnings.extend(
                f"{concern['description']}." for concern in _synset_concerns(pk)
            )

        if warnings:
            context["warnings"] = warnings
            context["new_status"] = status
            context["new_status_label"] = Synset.Status(status).label
        else:
            synset.status = status
            synset.save(update_fields=["status"])

    response = render(
        request,
        "editor/snippets/_status_control.html",
        context,
    )
    _add_assignment_step(request, response, lock)
    return response


def synset_definition(request, pk):
    # An invalid form re-renders the whole detail page
    synset = get_object_or_404(_synsets_for_detail_page(), pk=pk)

    if request.method == "GET":
        return redirect("editor:synset_detail", pk=pk)

    if request.method == "POST":
        _check_can_edit(request.user, synset)
        form = DefinitionForm(request.POST)
        if form.is_valid():
            synset.definition = form.cleaned_data["definition"]
            updated_fields = ["definition"]
            _save_updated_synset(synset, updated_fields)

            return redirect("editor:synset_detail", pk=pk)
        else:
            context = _synset_page_context(request, synset=synset)
            context["definition_form"] = form
            return render(request, "editor/synset_detail.html", context)

    return HttpResponseNotAllowed(["GET", "POST"])


@require_GET
def search_words_htmx(request, pk):
    if not (q := _normalise_word_text(request.GET.get("q", ""))):
        return HttpResponse("", content_type="text/html")

    synset = get_object_or_404(Synset.objects.select_related("wordnet", "pos"), pk=pk)
    same_language_and_pos = Word.objects.filter(
        language=synset.wordnet.language_id, pos=synset.pos_id
    )
    # One more than we show, to know whether there are more matches
    words = list(
        same_language_and_pos.filter(text__unaccent__icontains=q)
        .exclude(sense__synset=synset)
        .order_by(Length("text"), "text")[: SEARCH_RESULTS_LIMIT + 1]
    )
    # A separate query, as `words` leaves out this synset's words and gets cut off.
    # Case and accents count: isiZulu's iSonto and isonto can be different words, and
    # Tshivenda's ṱ and t are different letters. Such a near match is listed in
    # `words`, right above the option to create the new word.
    exact_match = (
        same_language_and_pos.filter(text=q)
        .annotate(
            in_synset=Exists(Sense.objects.filter(synset=synset, word=OuterRef("pk")))
        )
        .first()
    )

    # Why the typed text can't be created as a new word, if it can't
    if not synset.pos.allowed:
        error = _pos_not_allowed_error(synset)
    elif len(q) > WORD_TEXT_MAX_LENGTH:
        error = _word_too_long_error()
    else:
        error = None

    context = {
        "q": q,
        "synset": synset,
        "words": words[:SEARCH_RESULTS_LIMIT],
        "has_more": len(words) > SEARCH_RESULTS_LIMIT,
        "already_linked": exact_match is not None and exact_match.in_synset,
        "can_create": exact_match is None and error is None,
        "error": error,
    }
    return render(
        request,
        "editor/snippets/_word_results.html",
        context,
    )


@require_POST
def delete_synset_example_htmx(request, synset_pk, pk):
    synset = get_object_or_404(Synset, pk=synset_pk)
    _check_can_edit(request.user, synset)
    context = {}
    try:
        synsetexample = SynsetExample.objects.get(pk=pk)
        if synset_pk != synsetexample.synset_id:
            context["error"] = _(
                "Attempted to delete a synset example not belonging to this synset."
            )
        else:
            synsetexample.delete()
    except SynsetExample.DoesNotExist:
        # We wanted it gone, so let's not complain. Could be a race condition between
        # different users/windows, or a retry due to an unreceived response.
        pass

    contex = {"synset": synset, "synset_examples": _synset_examples(synset)}
    return render(
        request,
        "editor/snippets/_synsetexample.html",
        contex,
    )


@require_POST
def add_sense_htmx(request, pk):
    """Link a word to the synset: an existing one, or a new one created from its text."""
    synset = get_object_or_404(Synset.objects.select_related("wordnet", "pos"), pk=pk)
    lock = _check_can_edit(request.user, synset)

    if "word_text" in request.POST:
        word, error = _find_or_create_word(request.POST["word_text"], synset)
    else:
        word = get_object_or_404(
            Word.objects.select_related("pos"), pk=request.POST.get("word_pk")
        )
        error = _word_mismatch_error(word, synset)

    already_linked_word = None
    sense = None
    if not error:
        sense, created = Sense.objects.get_or_create(synset=synset, word=word)
        if created:
            _save_updated_synset(synset)
        else:
            # The template words the message, so it can show the word in bold
            already_linked_word = word

    senses = _senses(synset)
    context = {
        "synset": synset,
        "lock": lock,
        "senses": senses,
        "saved_pk": sense.pk if sense else None,
        "already_linked_word": already_linked_word,
    }
    if error:
        context["error"] = error
    return _render_with_summary(
        request, "editor/snippets/_sense_list.html", context, senses=senses
    )


@require_POST
def delete_sense_htmx(request, synset_pk, sense_pk):
    # The word list checks the POS, to offer adding words
    synset = get_object_or_404(Synset.objects.select_related("pos"), pk=synset_pk)
    lock = _check_can_edit(request.user, synset)
    sense = get_object_or_404(Sense.objects.select_related("synset"), pk=sense_pk)

    context = {
        "synset": synset,
        "lock": lock,
        "senses": _senses(synset),
    }

    if sense.synset_id != synset_pk:
        context["error"] = _(
            "Attempted to delete a sense not belonging to this synset."
        )
        return _render_with_summary(
            request,
            "editor/snippets/_sense_list.html",
            context,
            senses=context["senses"],
        )
    sense.delete()
    _save_updated_synset(synset)
    return _render_with_summary(
        request, "editor/snippets/_sense_list.html", context, senses=context["senses"]
    )


def _render_sense_item(request, synset, sense, lock, failed_form=None, saved_pk=None):
    # A form that failed validation is attached to the sense, so the template can
    # re-open that one form with its errors (see the `example_form` filter). It isn't
    # a model field; it only exists on this instance, for this response.
    prefetch_related_objects([sense], _examples_prefetch())
    sense.failed_form = failed_form
    context = {
        "synset": synset,
        "lock": lock,
        "sense": sense,
        # Briefly highlights the example just saved, which sorting may have moved
        "saved_pk": saved_pk,
    }
    return _render_with_summary(request, "editor/snippets/_sense_item.html", context)


@require_POST
def save_sense_example_htmx(request, synset_pk, example_pk=None):
    # Adds an example without example_pk, edits one with it. Filtering on the synset
    # rejects a sense or example from another synset (404), and select_related
    # brings the synset along, so it needs no query of its own.
    if example_pk is None:
        sense = get_object_or_404(
            Sense.objects.select_related("word__pos", "synset"),
            pk=request.POST.get("sense_pk"),
            synset_id=synset_pk,
        )
        example = SenseExample(sense=sense)
    else:
        example = get_object_or_404(
            SenseExample.objects.select_related("sense__word__pos", "sense__synset"),
            pk=example_pk,
            sense__synset_id=synset_pk,
        )
        sense = example.sense
    synset = sense.synset
    lock = _check_can_edit(request.user, synset)
    form = SenseExampleForm(request.POST, instance=example)
    if not form.is_valid():
        return _render_sense_item(request, synset, sense, lock, failed_form=form)
    # A new example always counts as changed. For an edit, saving unchanged text
    # shouldn't cost a reviewed synset its status.
    if not form.has_changed():
        return _render_sense_item(request, synset, sense, lock)
    form.save()
    _save_updated_synset(synset)
    return _render_sense_item(request, synset, sense, lock, saved_pk=example.pk)


@require_POST
def delete_sense_example_htmx(request, synset_pk, example_pk):
    example = get_object_or_404(
        SenseExample.objects.select_related("sense__word__pos", "sense__synset"),
        pk=example_pk,
        sense__synset_id=synset_pk,
    )
    sense = example.sense
    synset = sense.synset
    lock = _check_can_edit(request.user, synset)
    example.delete()
    _save_updated_synset(synset)
    return _render_sense_item(request, synset, sense, lock)


@require_GET
def add_relation_form_htmx(request, pk):
    synset = get_object_or_404(Synset, pk=pk)

    if r_type := request.GET.get("type"):
        template = "editor/snippets/_add_relation.html"
        rel_type = get_object_or_404(RelationType.objects.active(), pk=r_type)
    else:
        template = "editor/snippets/_add_relation_new.html"

    context = {
        "synset": synset,
        "type_id": rel_type.id if r_type else None,
        "direction": request.GET.get("direction"),
        "types": RelationType.objects.active().order_by("name"),
    }
    return render(
        request,
        template,
        context,
    )


def search_synsets_htmx(request, pk):
    if not (q := request.GET.get("q", "").strip()):
        return HttpResponse("", content_type="text/html")

    wordnet = get_object_or_404(Wordnet, pk=pk)
    synsets = Synset.objects.filter(wordnet_id=wordnet.id).only(
        "display_name", "definition"
    )
    exact_word_q = Sense.objects.filter(
        synset_id=OuterRef("pk"),
        word__language_id=wordnet.language_id,
        word__text__unaccent__iexact=q,
    )
    if len(q) < MIN_CONTAINS_SEARCH_LENGTH:
        short_whole_words = True
    else:
        short_whole_words = False
    all_matches = list(
        make_search_qs(
            synsets, q, short_whole_words, language_id=wordnet.language_id
        ).annotate(is_exact=Exists(exact_word_q))
    )
    exact_synsets = []
    other_synsets = []

    for synset in all_matches:
        if synset.is_exact:
            exact_synsets.append(synset)
        else:
            other_synsets.append(synset)
    context = {
        "q": q,
        "synsets": exact_synsets + other_synsets[:SEARCH_RESULTS_LIMIT],
        "has_more": len(other_synsets) > SEARCH_RESULTS_LIMIT,
        "whole_words_only": short_whole_words,
        "min_contains_length": MIN_CONTAINS_SEARCH_LENGTH,
    }
    return render(
        request,
        "editor/snippets/_synset_results.html",
        context,
    )


@require_POST
def add_relation_htmx(request, pk):
    synset = get_object_or_404(Synset, pk=pk)
    # Checks this synset's lock only, not the other synset's. The relation shows on
    # both synsets' pages, but the edit is made here, and only this synset is set to
    # draft.
    lock = _check_can_edit(request.user, synset)

    type_id = request.POST.get("type")
    direction = request.POST.get("direction")
    target_synset_pk = request.POST.get("target_pk")
    target_synset = get_object_or_404(Synset, pk=target_synset_pk)

    if direction == "outgoing":
        synset_from = synset
        synset_to = target_synset
    elif direction == "incoming":
        synset_from = target_synset
        synset_to = synset
    else:
        context = _synset_card_context(synset=synset, lock=lock)
        context["error"] = _("Invalid relation direction")
        return _render_with_summary(request, "editor/snippets/_relations.html", context)

    if target_synset.wordnet_id != synset.wordnet_id:
        context = _synset_card_context(synset=synset, lock=lock)
        context["error"] = _("Synsets belong to different wordnets")
        return _render_with_summary(request, "editor/snippets/_relations.html", context)
    if target_synset.pk == synset.pk:
        context = _synset_card_context(synset=synset, lock=lock)
        context["error"] = _("A synset cannot be related to itself")
        return _render_with_summary(request, "editor/snippets/_relations.html", context)

    rel_type = get_object_or_404(RelationType.objects.active(), id=type_id)
    if Relation.objects.filter(
        synset_from=synset_to, synset_to=synset_from, type=rel_type
    ).exists():
        context = _synset_card_context(synset=synset, lock=lock)
        context["error"] = _("This relation already exists in the opposite direction")
        return _render_with_summary(request, "editor/snippets/_relations.html", context)
    elif Relation.objects.filter(
        synset_from=synset_from, synset_to=synset_to, type=rel_type
    ).exists():
        context = _synset_card_context(synset=synset, lock=lock)
        context["error"] = _("This relation already exists")
        return _render_with_summary(request, "editor/snippets/_relations.html", context)
    rel = Relation.objects.create(
        synset_from=synset_from, synset_to=synset_to, type=rel_type
    )
    if synset.status != Synset.Status.DRAFT:
        synset.status = Synset.Status.DRAFT
        synset.save(update_fields=["status"])
    return _render_with_summary(
        request,
        "editor/snippets/_relations.html",
        context=_synset_card_context(synset=synset, lock=lock, saved_pk=rel.pk),
    )


@require_POST
def delete_relation_htmx(request, synset_pk, rel_pk):
    synset = get_object_or_404(Synset, pk=synset_pk)
    # Checks this synset's lock only, as when adding a relation
    lock = _check_can_edit(request.user, synset)
    context = {}
    try:
        relation = Relation.objects.get(pk=rel_pk)
        if synset_pk not in (relation.synset_from_id, relation.synset_to_id):
            context["error"] = _(
                "Attempted to delete a relation not belonging to this synset."
            )
        else:
            relation.delete()
            _save_updated_synset(synset)
    except Relation.DoesNotExist:
        # We wanted it gone, so let's not complain. Could be a race condition between
        # different users/windows, or a retry due to an unreceived response.
        pass
    context.update(_synset_card_context(synset=synset, lock=lock))
    return _render_with_summary(
        request,
        "editor/snippets/_relations.html",
        context=context,
    )


@require_GET
def link_synset_form_htmx(request, pk):
    synset = get_object_or_404(Synset, pk=pk)
    context = {"source_wordnet": settings.SOURCE_WORDNET_ID, "synset": synset}
    return render(request, "editor/snippets/_link_synset.html", context)


@require_POST
def link_synset_htmx(request, pk):
    # Links the source synset given by `target_pk`, or unlinks it if that's empty.
    # Neither changes the status: the link isn't part of the synset's content.
    # The card's POS warning names both synsets' languages and parts of speech.
    synset = get_object_or_404(
        Synset.objects.select_related("pos", "wordnet__language"), pk=pk
    )
    _check_can_edit(request.user, synset)
    target_synset = None
    if target_pk := request.POST.get("target_pk"):
        # Only a synset in the source wordnet can be linked, and never the synset
        # itself. Anything else is a 404, as if the target didn't exist.
        target_synset = get_object_or_404(
            Synset.objects.select_related("pos", "wordnet__language")
            .filter(wordnet_id=settings.SOURCE_WORDNET_ID)
            .exclude(pk=synset.pk),
            pk=target_pk,
        )
    # Linking the synset that's already linked, or unlinking when nothing is linked,
    # saves nothing. Assigning it anyway gives the card the target's wordnet, language
    # and POS without another query.
    changed = synset.copied_from_id != (target_synset.pk if target_synset else None)
    synset.copied_from = target_synset
    if changed:
        synset.save(update_fields=["copied_from"])
    context = {
        "synset": synset,
        "card": _source_synset_card_context(synset),
        # Briefly highlights the card, so the user sees the result of their click
        "just_saved": True,
    }
    return render(request, "editor/snippets/_source_synset.html", context)


@require_GET
def clear_htmx(request):
    return HttpResponse("", content_type="text/html")
