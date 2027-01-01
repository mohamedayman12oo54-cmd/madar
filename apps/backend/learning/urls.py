from django.urls import path

from . import views as v

urlpatterns = [
    path("", v.ExamListCreateView.as_view()),
    path("<int:pk>/", v.ExamDetailView.as_view()),
    path("<int:pk>/publish/", v.ExamPublishView.as_view()),
    path("<int:pk>/results/", v.ExamResultsView.as_view()),
    path("<int:pk>/reopen/", v.ExamReopenView.as_view()),
    path("<int:pk>/duplicate/", v.ExamDuplicateView.as_view()),
    path("<int:pk>/analysis/", v.ExamAnalysisView.as_view()),
    path("<int:pk>/remind/", v.ExamRemindView.as_view()),
    path("<int:pk>/export/", v.ExamExportView.as_view()),
    path("images/", v.ExamImageUploadView.as_view()),
    path("images/<int:image_id>/", v.ExamImageView.as_view()),
]
