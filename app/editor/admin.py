from django.contrib import admin
from django.utils.translation import gettext_lazy as _
from simple_history.admin import SimpleHistoryAdmin

from editor.models import Assignment


class CompletedFilter(admin.SimpleListFilter):
    """Filter assignments by whether they are completed, in words rather than by date."""

    title = _("completed")
    parameter_name = "completed"

    def lookups(self, request, model_admin):
        return [("yes", _("Completed")), ("no", _("Not completed"))]

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.filter(completion_date__isnull=False)
        if self.value() == "no":
            return queryset.filter(completion_date__isnull=True)
        return queryset


class AssignmentAdmin(SimpleHistoryAdmin):
    list_filter = [
        "target_wordnet",
        "goal",
        "user",
        "assigner",
        CompletedFilter,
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
        "completion_date",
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
