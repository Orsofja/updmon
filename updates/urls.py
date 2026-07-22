from django.urls import path

from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("distributions/", views.distribution_list, name="distribution_list"),
    path("distributions/new/", views.distribution_create, name="distribution_create"),
    path("distributions/export.xlsx", views.export_distributions, name="export_distributions"),
    path("distributions/<int:pk>/", views.distribution_detail, name="distribution_detail"),
    path("distributions/<int:pk>/acknowledge/", views.acknowledge_distribution_warning, name="acknowledge_distribution_warning"),
    path("distributions/<int:pk>/clear-warning/", views.clear_distribution_warning, name="clear_distribution_warning"),
    path("distributions/<int:pk>/edit/", views.distribution_edit, name="distribution_edit"),
    path("distributions/<int:pk>/archive/", views.archive_distribution, name="archive_distribution"),
    path("distributions/<int:pk>/link-placeholder/", views.link_placeholder_distribution, name="link_placeholder_distribution"),
    path("distributions/<int:pk>/split-merged/<int:merged_pk>/", views.split_merged_distribution, name="split_merged_distribution"),
    path("distributions/<int:pk>/delete-placeholder/", views.delete_placeholder_distribution, name="delete_placeholder_distribution"),
    path("distributions/<int:pk>/delete-erroneous/", views.delete_erroneous_distribution, name="delete_erroneous_distribution"),
    path("imports/excel/", views.excel_import, name="excel_import"),
    path("imports/xml/", views.xml_import, name="xml_import"),
    path("imports/", views.import_log, name="import_log"),
    path("actions/", views.action_log, name="action_log"),
    path("review/", views.review_issues, name="review_issues"),
    path("archive/", views.archive, name="archive"),
    path("archive/<int:pk>/restore/", views.restore_archived, name="restore_archived"),
    path("settings/thresholds/", views.threshold_settings, name="threshold_settings"),
    path("settings/users/", views.user_list, name="user_list"),
    path("settings/users/new/", views.user_create, name="user_create"),
    path("settings/users/<int:pk>/password/", views.user_password_change, name="user_password_change"),
    path("settings/curators/<str:code>/", views.curator_account_edit, name="curator_account_edit"),
    path("analytics/", views.analytics, name="analytics"),
]
