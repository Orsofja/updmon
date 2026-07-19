from django.urls import path

from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("distributions/", views.distribution_list, name="distribution_list"),
    path("distributions/new/", views.distribution_create, name="distribution_create"),
    path("distributions/export.xlsx", views.export_distributions, name="export_distributions"),
    path("distributions/<int:pk>/", views.distribution_detail, name="distribution_detail"),
    path("distributions/<int:pk>/edit/", views.distribution_edit, name="distribution_edit"),
    path("imports/excel/", views.excel_import, name="excel_import"),
    path("imports/xml/", views.xml_import, name="xml_import"),
    path("imports/", views.import_log, name="import_log"),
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
