from django import forms
from django.contrib import admin
from django.contrib.auth.models import User
from django.db.models import Exists, OuterRef
from django.http import HttpResponseRedirect
from django.shortcuts import reverse
from django.utils import timezone
from django.utils.http import urlencode
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from django_admin_action_forms import (
    AdminActionForm,
    AdminActionFormsMixin,
    action_with_form,
)
from nested_admin import NestedModelAdmin, NestedStackedInline, NestedTabularInline
from simple_history.admin import SimpleHistoryAdmin
from simple_history.utils import bulk_create_with_history

from editor.models import Assignment
from lex.concerns import CONCERN_MODELS
from lex.models import (
    Language,
    PartOfSpeech,
    Relation,
    RelationType,
    Sense,
    SenseExample,
    Synset,
    SynsetExample,
    Word,
    Wordnet,
)


class NoRelatedWidgetsInlineMixin:
    def get_formset(self, request, obj=None, **kwargs):
        formset = super().get_formset(request, obj, **kwargs)
        for field_name, field in formset.form.base_fields.items():
            if hasattr(field.widget, "can_add_related"):
                field.widget.can_add_related = False
                field.widget.can_change_related = False
                field.widget.can_delete_related = False
                if field_name == "type":
                    field.widget.can_view_related = False
        return formset


# Only provides add buttons, no change or delete
class OnlyAddWidgetsInlineMixin:
    def get_formset(self, request, obj=None, **kwargs):
        formset = super().get_formset(request, obj, **kwargs)
        for field_name, field in formset.form.base_fields.items():
            if hasattr(field.widget, "can_add_related"):
                field.widget.can_change_related = False
                field.widget.can_delete_related = False
                if field_name == "type":
                    field.widget.can_view_related = False
        return formset


class LanguageAdmin(admin.ModelAdmin):
    list_display = ["iso_code", "name"]
    ordering = ["iso_code", "name"]

    def get_readonly_fields(self, request, obj=None):
        if obj:
            return ("iso_code",)
        return super().get_readonly_fields(request, obj)


class PartOfSpeechAdmin(admin.ModelAdmin):
    list_display = ["name", "short_name", "allowed"]
    ordering = ["name"]


class ConcernFilter(admin.SimpleListFilter):
    title = _("concern")
    parameter_name = "concern"

    def _concerns(self):
        for model in CONCERN_MODELS.values():
            for concern in model.objects.concerns():
                yield model, concern

    def lookups(self, request, model_admin):
        return [
            (
                concern["key"],
                f"{model._meta.verbose_name.capitalize()}: {concern['name']}",
            )
            for model, concern in self._concerns()
        ]

    def queryset(self, request, queryset):
        for _model, concern in self._concerns():
            if concern["key"] == self.value():
                return queryset.filter(pk__in=concern["synsets"].values("pk"))
        return queryset


class AssignedFilter(admin.SimpleListFilter):
    """Filter synsets by whether anyone has an assignment on them."""

    title = _("assigned")
    parameter_name = "assigned"

    def lookups(self, request, model_admin):
        return [("yes", _("Assigned")), ("no", _("Not assigned"))]

    def queryset(self, request, queryset):
        assigned = Assignment.objects.filter(target_synset=OuterRef("pk"))
        if self.value() == "yes":
            return queryset.filter(Exists(assigned))
        if self.value() == "no":
            return queryset.exclude(Exists(assigned))
        return queryset


class AssignSynsetsForm(AdminActionForm):
    user = forms.ModelChoiceField(
        label=_("Assign to"),
        queryset=User.objects.filter(is_active=True).order_by("username"),
    )
    goal = forms.ChoiceField(
        label=_("Goal"),
        choices=Assignment.Goal.choices,
        initial=Assignment.Goal.TO_COMPLETE,
    )
    instructions = forms.CharField(
        label=_("Instructions"),
        required=False,
        widget=forms.Textarea(),
        help_text=_("What to do with each synset, e.g. “Add the missing definition”."),
    )
    due_date = forms.DateField(
        label=_("Due Date"),
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
        help_text=_("Date by which the goal should be completed."),
    )

    def clean_due_date(self):
        due_date = self.cleaned_data["due_date"]
        if due_date and due_date < timezone.localdate():
            raise forms.ValidationError(_("Can't be in the past."))
        return due_date

    class Meta:
        list_objects = False
        help_text = _("Each selected synset becomes an assignment for this user.")
        confirm_button_text = _("Assign")


class SynsetAdmin(AdminActionFormsMixin, NestedModelAdmin, SimpleHistoryAdmin):
    list_filter = ["wordnet", "status", "pos", ConcernFilter, AssignedFilter]
    actions = ["assign_synsets"]

    @action_with_form(
        AssignSynsetsForm,
        description=_("Assign selected synsets to a user"),
    )
    def assign_synsets(self, request, queryset, data):
        user = data["user"]
        synsets = list(queryset.order_by().values_list("pk", "wordnet_id"))

        # Skip synsets the unique constraints on Assignment would reject, so one
        # conflict doesn't fail the whole batch
        skipped = Assignment.conflicting_synsets(
            user, data["goal"], [pk for pk, _wordnet in synsets]
        )

        new = [
            Assignment(
                user=user,
                assigner=request.user,
                goal=data["goal"],
                instructions=data["instructions"],
                target_synset_id=pk,
                target_wordnet_id=wordnet_id,
                due_date=data["due_date"],
            )
            for pk, wordnet_id in synsets
            if pk not in skipped
        ]

        bulk_create_with_history(new, Assignment, default_user=request.user)

        messages = [
            ngettext(
                "%(count)d synset assigned to %(user)s.",
                "%(count)d synsets assigned to %(user)s.",
                len(new),
            )
            % {"count": len(new), "user": user}
        ]
        if skipped:
            messages.append(
                ngettext(
                    "Skipped %(count)d synset that was already assigned.",
                    "Skipped %(count)d synsets that were already assigned.",
                    len(skipped),
                )
                % {"count": len(skipped)}
            )

        self.message_user(request, " ".join(messages))

    # Django goes wonky and joins with unnecessary tables without this:
    list_select_related = ["pos"]
    list_display = ["__str__", "pos"]
    search_fields = ["id", "sense__word__text", "definition"]
    raw_id_fields = ("copied_from",)
    exclude = ["display_name"]
    ordering = ["display_name"]

    def get_form(self, request, obj=None, **kwargs):
        form = super().get_form(request, obj, **kwargs)
        for field_name, field in form.base_fields.items():
            if field_name == "definition":
                field.widget = forms.Textarea(attrs={"rows": 3})

            if hasattr(field.widget, "can_add_related"):
                field.widget.can_add_related = False
                field.widget.can_change_related = False
                field.widget.can_delete_related = False
                if field_name in ("wordnet", "pos"):
                    field.widget.can_view_related = False
        return form

    def get_inlines(self, request, obj):
        if not obj or not obj.display_name:
            return [self.SenseInline, self.SynsetExampleInline]
        else:
            return [
                self.SenseInline,
                self.SynsetExampleInline,
                self.RelationInlineFrom,
                self.RelationInlineTo,
            ]

    def render_change_form(
        self, request, context, add=False, change=False, form_url="", obj=None
    ):
        if not obj or not obj.display_name:
            context["show_save"] = False
            context["show_save_as_new"] = False
            context["show_save_and_add_another"] = False
        return super().render_change_form(
            request, context, add=add, change=change, form_url=form_url, obj=obj
        )

    def save_model(self, request, obj, form, change):
        """We override this method to inject change reasons for synset field changes."""
        changes = []
        try:
            old_synset = Synset.objects.get(pk=obj.pk)
        except Synset.DoesNotExist:
            changes.append(("Added synset", f"'{obj.definition}'"))
            old_synset = None

        if old_synset:
            for changed_field in form.changed_data:
                old_value = getattr(old_synset, changed_field)
                new_value = getattr(obj, changed_field)
                changes.append(
                    (f"Changed synset's {changed_field}", f"{old_value} → {new_value}.")
                )

        if changes:
            change_msgs = [": ".join(c) for c in changes]
            change_reason_msg = "; ".join(change_msgs)
            obj._change_details = change_reason_msg

        return super().save_model(request, obj, form, change)

    def save_formset(self, request, form, formset, change):
        """We override this method to inject change reasons for inline changes."""

        changes = []
        for f in formset.forms:
            # deletions
            # f.instance._state.adding = False where f has been added to the DB
            # See: https://docs.djangoproject.com/en/6.0/ref/models/instances/#state
            if not f.instance._state.adding and f in formset.deleted_forms:
                old_obj = f.instance
                model_class = type(f.instance)
                changes.append(f"Deleted {model_class._meta.verbose_name}: {old_obj}")
            # changes
            elif f.has_changed() and not f.instance._state.adding:
                new_obj = f.instance
                model_class = type(f.instance)
                old_obj = model_class.objects.get(pk=new_obj.pk)
                for c in f.changed_data:
                    old_value = getattr(old_obj, c)
                    new_value = getattr(new_obj, c)
                    changes.append(
                        f"Changed {c} of {model_class._meta.verbose_name} '{old_obj}': {old_value} → {new_value}"
                    )
            # additions
            elif f.has_changed():
                new_obj = f.instance
                model_class = type(f.instance)
                changes.append(f"Added {model_class._meta.verbose_name}: {new_obj}")

        if changes:
            change_reason_msg = "; ".join(changes)
            formset.instance._change_details = change_reason_msg
            formset.instance.save()

        return super().save_formset(request, form, formset, change)

    # Override Django simple-history to show custom view
    def history_view(self, request, object_id, extra_context=None):
        params = {"source": "synset"}
        return HttpResponseRedirect(
            reverse("admin:synset_contributions_view", args=[object_id])
            + "?"
            + urlencode(params)
        )

    class SenseInline(OnlyAddWidgetsInlineMixin, NestedTabularInline):
        model = Sense
        autocomplete_fields = ["word"]
        extra = 0
        verbose_name = _("Associated word")
        verbose_name_plural = _("Associated words")

        class SenseExampleInline(NestedStackedInline):
            model = SenseExample
            extra = 0
            verbose_name = _("Usage example")
            verbose_name_plural = _("Usage examples")

        inlines = [SenseExampleInline]

    class SynsetExampleInline(NestedStackedInline):
        model = SynsetExample
        extra = 0

    class RelationInlineFrom(NoRelatedWidgetsInlineMixin, NestedTabularInline):
        model = Relation
        exclude = ["display_name"]
        fk_name = "synset_from"
        readonly_fields = ("display_from",)
        fields = ("display_from", "type", "synset_to")
        raw_id_fields = ("synset_to",)
        extra = 0
        verbose_name = _("Relation from this synset to another")
        verbose_name_plural = _("Relations from this synset to another")

        def display_from(self, obj):
            return str(obj.synset_from)

        def get_queryset(self, request):
            return (
                super()
                .get_queryset(request)
                .select_related("synset_from", "synset_to", "type")
            )

        display_from.short_description = _("This synset")

    class RelationInlineTo(NoRelatedWidgetsInlineMixin, NestedTabularInline):
        model = Relation
        exclude = ["display_name"]
        fk_name = "synset_to"
        readonly_fields = ("display_to",)
        fields = ("synset_from", "type", "display_to")
        raw_id_fields = ("synset_from",)
        extra = 0
        verbose_name = _("Relation from another synset to this synset")
        verbose_name_plural = _("Relations from another synset to this synset")

        def display_to(self, obj):
            return str(obj.synset_to)

        def get_queryset(self, request):
            return (
                super()
                .get_queryset(request)
                .select_related("synset_from", "synset_to", "type")
            )

        display_to.short_description = _("This synset")

    inlines = [SenseInline, SynsetExampleInline, RelationInlineFrom, RelationInlineTo]


# TODO : think about changing inheritance to SimpleHistoryAdmin
class WordAdmin(admin.ModelAdmin):
    list_filter = ["language", "pos"]
    list_display = ["text", "pos"]
    search_fields = ["text"]
    ordering = ["text"]

    class SenseInline(NoRelatedWidgetsInlineMixin, admin.TabularInline):
        model = Sense
        autocomplete_fields = ["synset"]
        extra = 1
        verbose_name = _("Associated synset")
        verbose_name_plural = _("Associated synsets")

    def get_inlines(self, request, obj):
        return [self.SenseInline]


class WordnetAdmin(admin.ModelAdmin):
    list_display = ["name", "language"]
    ordering = ["name"]


class RelationTypeAdmin(admin.ModelAdmin):
    ordering = ["name"]
    list_display = ["name", "allowed"]
    list_filter = ["allowed"]


class RelationAdmin(SimpleHistoryAdmin):
    list_display = ["type", "synset_from", "synset_to"]
    list_display_links = list_display
    # Django goes wonky and joins with a lot of unnecessary tables without this:
    list_select_related = ["type", "synset_from", "synset_to"]
    list_filter = ["type", "synset_from__wordnet", "synset_from__pos"]
    search_fields = ["synset_from__display_name", "synset_to__display_name"]
    raw_id_fields = ("synset_from", "synset_to")
    readonly_fields = ["display_name"]


admin.site.register(Language, LanguageAdmin)
admin.site.register(Wordnet, WordnetAdmin)
admin.site.register(Synset, SynsetAdmin)
admin.site.register(Word, WordAdmin)
admin.site.register(PartOfSpeech, PartOfSpeechAdmin)
admin.site.register(RelationType, RelationTypeAdmin)
admin.site.register(Relation, RelationAdmin)


# Add concerns to the Django admin app list.
def get_augmented_app_list(request, app_label=None):
    app_list = admin.sites.AdminSite.get_app_list(
        admin.site,
        request,
        app_label=app_label,
    )

    for app in app_list:
        if app["app_label"] == "lex":
            app["models"].append(
                {
                    "name": _("Concerns"),
                    "object_name": "Concerns",
                    "perms": {
                        "add": False,
                        "change": False,
                        "delete": False,
                        "view": True,
                    },
                    "admin_url": reverse("concerns_report"),
                    "add_url": None,
                    "view_only": True,
                }
            )

    return app_list


admin.site.get_app_list = get_augmented_app_list
