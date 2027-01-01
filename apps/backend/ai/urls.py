from django.urls import path

from . import agent_views, views

urlpatterns = [
    path("state-recommendations/", views.StateRecommendationSubmitView.as_view()),
    path("operations/", views.AIOperationListSubmitView.as_view()),
    path("operations/<int:pk>/", views.AIOperationDetailView.as_view()),
    # Intelligent Student Monitoring Agent (Stage 04) - disabled by default, owner teacher only.
    path("agent/status/", agent_views.AgentStatusView.as_view()),
    path("agent/settings/", agent_views.AgentSettingsView.as_view()),
    path("agent/analyses/", agent_views.AgentAnalysisSubmitView.as_view()),
    path("agent/runs/<int:pk>/", agent_views.AgentRunDetailView.as_view()),
    path("agent/enrollments/<int:pk>/", agent_views.AgentEnrollmentOverviewView.as_view()),
    path("agent/proposals/", agent_views.AgentProposalListView.as_view()),
    path("agent/proposals/<str:proposal_id>/<str:action>/", agent_views.AgentProposalActionView.as_view()),
    path("agent/activity/", agent_views.AgentActivityView.as_view()),
]
