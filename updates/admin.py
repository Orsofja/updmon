from django.contrib import admin

from .models import (
    BankSnapshot,
    ClientDistribution,
    ClientChangeLog,
    ClientPresenceHistory,
    CuratorAccount,
    DistributionStatusSnapshot,
    ImportBatch,
    ImportIssue,
    StatusSnapshot,
    StatusThreshold,
    UpdateEvent,
    UserActionLog,
    XmlImport,
)


@admin.register(ClientDistribution)
class ClientDistributionAdmin(admin.ModelAdmin):
    list_display = ("distr_no", "client_title", "curator_name", "payed_till", "state", "disappeared_at")
    list_filter = ("state", "curator_code", "curator_name")
    search_fields = ("distr_no", "client_title", "phone", "email", "contact_name")


@admin.register(ImportBatch)
class ImportBatchAdmin(admin.ModelAdmin):
    list_display = ("import_type", "status", "source_name", "started_at", "finished_at", "success_items", "warning_items", "error_items")
    list_filter = ("import_type", "status")
    search_fields = ("source_name",)


@admin.register(ImportIssue)
class ImportIssueAdmin(admin.ModelAdmin):
    list_display = ("level", "source", "source_ref", "issue_type", "created_at")
    list_filter = ("level", "source", "issue_type")
    search_fields = ("source_ref", "description")


@admin.register(XmlImport)
class XmlImportAdmin(admin.ModelAdmin):
    list_display = ("source_filename", "file_distr_no", "xml_distr_no", "match_status", "imported_at")
    list_filter = ("match_status",)
    search_fields = ("source_filename", "file_distr_no", "xml_distr_no")


@admin.register(BankSnapshot)
class BankSnapshotAdmin(admin.ModelAdmin):
    list_display = ("distr_no", "directory", "n_cat", "compliance", "integrity_status", "created_at")
    list_filter = ("integrity_status", "compliance")
    search_fields = ("distr_no", "directory", "name")


@admin.register(UpdateEvent)
class UpdateEventAdmin(admin.ModelAdmin):
    list_display = ("distr_no", "event_date", "event_time", "kind", "docs", "complect")
    list_filter = ("kind",)
    search_fields = ("distr_no", "complect")


admin.site.register(ClientPresenceHistory)
admin.site.register(ClientChangeLog)
admin.site.register(UserActionLog)
admin.site.register(CuratorAccount)
admin.site.register(DistributionStatusSnapshot)
admin.site.register(StatusSnapshot)
admin.site.register(StatusThreshold)
