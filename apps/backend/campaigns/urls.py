from django.urls import path

from . import public

urlpatterns = [
    path("<str:token>/", public.CampaignInfoView.as_view()),
    path("<str:token>/submit/", public.CampaignSubmitView.as_view()),
]
