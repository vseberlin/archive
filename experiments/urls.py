"""Evaluation-only routes. Never include these in the staff application."""
from django.urls import path
from . import newspaper_evaluation, roof_trace

urlpatterns = [
    path('evaluations/newspaper/', newspaper_evaluation.packet, name='newspaper_evaluation'),
    path('evaluations/roof-trace/', roof_trace.index, name='roof_trace'),
    path('evaluations/roof-trace/<slug:key>/', roof_trace.case_detail, name='roof_trace_case'),
    path('evaluations/roof-trace/<slug:key>/image/', roof_trace.image, name='roof_trace_image'),
    path('evaluations/roof-trace/<slug:key>/save/', roof_trace.save, name='roof_trace_save'),
    path('evaluations/roof-trace/<slug:key>/compare/', roof_trace.compare, name='roof_trace_compare'),
]
