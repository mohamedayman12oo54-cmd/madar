from django.urls import path

from . import views as v

urlpatterns = [
    path("topics/", v.TopicListView.as_view()),
    path("topics/<int:pk>/", v.TopicDetailView.as_view()),
    path("content/<int:pk>/topics/", v.ContentTopicsView.as_view()),
    path("exams/<int:pk>/topics/", v.ExamTopicsView.as_view()),
    path("students/<int:pk>/mastery/", v.StudentMasteryView.as_view()),
]
