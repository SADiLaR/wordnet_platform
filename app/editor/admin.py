from django.contrib import admin
from django.utils.translation import gettext_lazy as _
from django.utils.translation import ngettext
from django_admin_action_forms import AdminActionFormsMixin, action_with_form
from rangefilter.filters import DateRangeFilterBuilder
from simple_history.admin import SimpleHistoryAdmin

from editor.models import Assignment
from lex.admin import AssignSynsetsForm


class EditAssignmentsForm(AssignSynsetsForm):
    """Bulk edit selected assignments: a blank field leaves that field unchanged."""

    # Exclude the goal field and make all remaining fields optional
    goal = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.required = False

    class Meta:
        help_text = _(
            "Provided values overwrite existing values. Blank fields are left unchanged on each assignment."
        )
        confirm_button_text = _("Save")


class DoneFilter(admin.SimpleListFilter):
    """Filter assignments by whether they are done, in words rather than by date."""

    title = _("done status")
    parameter_name = "done"

    def lookups(self, request, model_admin):
        return [("yes", _("Done")), ("no", _("Not done"))]

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.filter(done_at__isnull=False)
        if self.value() == "no":
            return queryset.filter(done_at__isnull=True)
        return queryset


class AssignmentAdmin(AdminActionFormsMixin, SimpleHistoryAdmin):
    actions = ["edit_assignments"]

    @action_with_form(
        EditAssignmentsForm,
        description=_("Edit selected assignments"),
    )
    def edit_assignments(self, request, queryset, data):
        changes = {
            name: data[name]
            for name in EditAssignmentsForm.base_fields
            if data.get(name)
        }
        updated = 0
        for assignment in queryset:
            for name, value in changes.items():
                setattr(assignment, name, value)
            assignment.save(update_fields=list(changes))
            updated += 1

        messages = [
            ngettext(
                "%(count)d assignment updated.",
                "%(count)d assignments updated.",
                updated,
            )
            % {"count": updated}
        ]

        self.message_user(request, " ".join(messages))

    list_filter = [
        "target_wordnet",
        "goal",
        "user",
        "assigner",
        DoneFilter,
        ("due_date", DateRangeFilterBuilder()),
    ]
    list_display = [
        "__str__",
        "user",
        "goal",
        "instructions",
        "target_wordnet",
        "source_synset",
        "target_synset",
        "assigner",
        "created_at",
        "due_date",
        "done_at",
    ]
    ordering = ["-created_at", "-pk"]
    raw_id_fields = [
        "source_synset",
        "target_synset",
    ]
    # The assigner is always whoever added the assignment, so nobody can
    # record someone else as having assigned work.
    readonly_fields = ["assigner", "created_at"]

    def save_model(self, request, obj, form, change):
        if not change:
            obj.assigner = request.user
        super().save_model(request, obj, form, change)


admin.site.register(Assignment, AssignmentAdmin)
