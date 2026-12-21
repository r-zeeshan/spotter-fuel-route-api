from django.urls import include, path
from django.views.generic import RedirectView

urlpatterns = [
    path("", RedirectView.as_view(url="/map/?start=New+York,+NY&finish=Los+Angeles,+CA")),
    path("", include("fuel.urls")),
]
