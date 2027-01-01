from django.urls import path

from . import checkin, class_pass, scanner, views

urlpatterns = [
    path("schedules/", views.ScheduleListCreateView.as_view()),
    path("schedules/<int:pk>/", views.ScheduleDetailView.as_view()),
    path("online/", views.OnlineHubView.as_view()),
    path("sessions/", views.SessionInstanceListCreateView.as_view()),
    path("sessions/bulk/", views.SessionBulkCreateView.as_view()),
    path("sessions/generate/", views.SessionGenerateView.as_view()),
    path("sessions/<int:pk>/", views.SessionInstanceDetailView.as_view()),
    path("sessions/<int:pk>/open/", views.SessionOpenView.as_view()),
    path("sessions/<int:pk>/close/", views.SessionCloseView.as_view()),
    path("sessions/<int:pk>/reopen/", views.SessionReopenView.as_view()),
    path("sessions/<int:pk>/checkin/", checkin.SessionCheckinView.as_view()),
    path("sessions/<int:pk>/roster/", views.SessionRosterView.as_view()),
    path("sessions/<int:pk>/attendance-from-joins/", views.AttendanceFromJoinsView.as_view()),
    path("sessions/<int:pk>/guest-candidates/", views.GuestCandidatesView.as_view()),
    path("sessions/<int:pk>/guests/", views.GuestCreateView.as_view()),
    path("sessions/<int:pk>/guests/<int:enrollment_id>/", views.GuestDetailView.as_view()),
    # --- public self check-in (no login): QR token + student phone + announced code ---
    path("checkin/<str:token>/", checkin.CheckinInfoView.as_view()),
    path("checkin/<str:token>/submit/", checkin.CheckinSubmitView.as_view()),
    # --- public: the guardian's one-lesson pass carried by the reminder ---
    path("class-pass/", class_pass.ClassPassView.as_view()),
    path("attendance/mark/", views.MarkAttendanceView.as_view()),
    path("recitation/mark/", views.MarkRecitationView.as_view()),
    # --- teacher QR scanner ---
    path("scan/resolve/", scanner.ScanResolveView.as_view()),
    path("scan/attendance/", scanner.ScanAttendanceView.as_view()),
    path("scan/recitation/", scanner.ScanRecitationView.as_view()),
    path("scan/payment/", scanner.ScanPaymentView.as_view()),
    path("scan/badge/<int:enrollment_id>/rotate/", scanner.RotateBadgeView.as_view()),
]
