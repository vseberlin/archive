from django.contrib import admin
from django.contrib.auth import views as auth
from django.contrib.staticfiles.views import serve
from django.urls import path

from .ui import newspaper_evaluation, roof_trace, views
from .ui.workbench import workbench_routes

urlpatterns = [
    *workbench_routes(views.index),
    path('evaluations/newspaper/', newspaper_evaluation.packet, name='newspaper_evaluation'),
    path('evaluations/roof-trace/', roof_trace.index, name='roof_trace'),
    path('evaluations/roof-trace/<slug:key>/', roof_trace.case_detail, name='roof_trace_case'),
    path('evaluations/roof-trace/<slug:key>/image/', roof_trace.image, name='roof_trace_image'),
    path('evaluations/roof-trace/<slug:key>/save/', roof_trace.save, name='roof_trace_save'),
    path('evaluations/roof-trace/<slug:key>/compare/', roof_trace.compare, name='roof_trace_compare'),
    path('research/', views.page_search, name='page_search'),
    path('research/packet/', views.research_packet, name='research_packet'),
    path('research/packet/media/<int:index>/', views.packet_media, name='packet_media'),
    path('research/packet/sources/<int:index>/', views.packet_source, name='packet_source'),
    path('research/leads/', views.image_leads, name='image_leads'),
    path('research/evidence/<slug:digest>/', views.retained_citation, name='retained_citation'),
    path('research/evidence/<slug:digest>/image/', views.retained_image, name='retained_image'),
    path('research/leads/<int:index>/<slug:side>/', views.image_lead_media, name='image_lead_media'),
    path('research/pages/<slug:key>/', views.extraction_citation, name='extraction_citation'),
    path('research/media/<slug:key>/', views.extraction_media, name='extraction_media'),
    path('research/sources/<slug:key>/', views.extraction_source, name='extraction_source'),
    path('login/', auth.LoginView.as_view(template_name='research_web/login.html'), name='login'),
    path('logout/', auth.LogoutView.as_view(), name='logout'),
    path('cases/<slug:key>/', views.case, name='case'),
    path('cases/<slug:key>/people/', views.people, name='people'),
    path('cases/<slug:key>/physical-object/', views.physical_object, name='physical_object'),
    path('cases/<slug:key>/citations/<slug:view_key>/', views.citation, name='citation'),
    path('cases/<slug:key>/review/<slug:assertion_key>/', views.review, name='review'),
    path('rebuild/', views.rebuild_projection, name='rebuild'),
    path('export/', views.export, name='export'),
    path('media/<slug:key>/<slug:view_key>/', views.media, name='media'),
    path('sources/<slug:key>/<slug:view_key>/', views.source, name='source'),
    path('admin/', admin.site.urls),
    # Loopback development only; serves packaged Django admin assets, no sample directory.
    path('static/<path:path>', serve, {'insecure': True}),
]
