from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from blog.accounts import RegisterView, LoginView, CurrentUserView, LogoutView
from blog import room_views

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', include('blog.urls')),
    path('api-token-auth/', LoginView.as_view(), name='api-login'),
    path('api/register/', RegisterView.as_view(), name='api-register'),
    path('api/me/', CurrentUserView.as_view(), name='api-me'),
    path('api/me/alerts/', room_views.my_alerts, name='my-alerts'),
    path('api/admin/room/', room_views.admin_room, name='admin-room'),
    path('api/admin/bag-records/', room_views.admin_bag_records, name='admin-bag-records'),
    path('api/edge/samples/', room_views.edge_samples, name='edge-samples'),
    path('api/logout/', LogoutView.as_view(), name='api-logout'),
]

urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
