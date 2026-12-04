import django_filters
from django import forms
from django.db.models import OuterRef, Q, Subquery
from django.db.models.functions import Length
from django.utils.translation import gettext_lazy as _
from django_filters import ModelMultipleChoiceFilter, MultipleChoiceFilter

from lex.models import PartOfSpeech, Sense, Synset, Wordnet

from .models import Assignment

MIN_DEFINITION_SEARCH_LENGTH = 4
# Shorter search terms only match whole words
MIN_CONTAINS_SEARCH_LENGTH = 3


def make_search_qs(queryset, search, short_whole_words=False, language_id=None):
    # For short searches, match whole words instead of searching and ranking
    # partial matches across the entire wordnet.
    short = short_whole_words and len(search) < MIN_CONTAINS_SEARCH_LENGTH
    if short:
        senses = Sense.objects.filter(word__text__unaccent__iexact=search)
    else:
        senses = Sense.objects.filter(word__text__unaccent__icontains=search)
    # Where the language is known only its words are searched
    if language_id is not None:
        senses = senses.filter(word__language_id=language_id)

    search_filter = Q(pk__in=senses.values("synset_id"))
    if search.isdigit():
        search_filter |= Q(pk=int(search))

    # Only search definitions for longer search terms.
    if len(search) >= MIN_DEFINITION_SEARCH_LENGTH:
        search_filter |= Q(definition__unaccent__icontains=search)

    queryset = queryset.filter(search_filter)
    if short:
        # Every matching word is the search itself, so there's nothing to rank by.
        return queryset.order_by("display_name", "pk")

    # Find Sense rows that belong to the current Synset and whose linked
    # Word matches the search text, so we can rank using the actual
    # matching word rather than the full display_name.
    matching_senses = (
        senses.filter(synset_id=OuterRef("pk"))
        .annotate(
            word_score=Length("word__text"),
        )
        .order_by(
            "word_score",
        )
    )
    return queryset.annotate(
        match_score=Subquery(matching_senses.values("word_score")[:1]),
    ).order_by(
        "match_score",
        "display_name",
        "pk",
    )


class SynsetFilter(django_filters.FilterSet):
    search = django_filters.CharFilter(method="ignore", label=_("Search"))

    pos = ModelMultipleChoiceFilter(
        label=_("Part of speech"),
        queryset=PartOfSpeech.objects.all().order_by("name"),
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        distinct=False,
    )

    wordnet = ModelMultipleChoiceFilter(
        label=_("Wordnet"),
        queryset=Wordnet.objects.all().order_by("name"),
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        distinct=False,
    )

    status = MultipleChoiceFilter(
        label=_("Status"),
        choices=Synset.Status.choices,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        distinct=False,
    )

    class Meta:
        model = Synset
        fields = ["pos", "wordnet", "status"]

    def filter_queryset(self, queryset):
        queryset = super().filter_queryset(queryset)
        search = self.form.cleaned_data.get("search", "").strip()

        if search:
            return make_search_qs(queryset, search, short_whole_words=True)
        return queryset

    def ignore(self, queryset, name, value):
        return queryset


class AssignmentFilter(django_filters.FilterSet):
    """Filters for the work list page, shown in the same sidebar as the browse page's."""

    # Named "wordnet", as on the browse page, rather than after the field.
    wordnet = ModelMultipleChoiceFilter(
        field_name="target_wordnet",
        label=_("Wordnet"),
        queryset=Wordnet.objects.all().order_by("name"),
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        distinct=False,
    )

    goal = MultipleChoiceFilter(
        label=_("Goal"),
        choices=Assignment.Goal.choices,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        distinct=False,
    )

    class Meta:
        model = Assignment
        fields = ["wordnet", "goal"]
