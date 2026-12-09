"""
URL configuration for habisin project.
"""
from django.conf import settings
from django.contrib import admin
from django.urls import include, path, re_path
from django.views.static import serve

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/', include('main.urls')),
    # Layani file media hasil upload (foto listing, profil toko, profil akun) termasuk saat DEBUG=False di PWS.
    re_path(r'^media/(?P<path>.*)$', serve, {'document_root': settings.MEDIA_ROOT}),
]
