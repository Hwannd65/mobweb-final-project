from rest_framework.authentication import TokenAuthentication
from rest_framework.permissions import BasePermission, SAFE_METHODS


def room_role(user):
    if not user.is_authenticated:
        return None
    if user.is_staff:
        return 'admin'
    if user.groups.filter(name='edge').exists():
        return 'edge'
    return 'member'


class IsEdge(BasePermission):
    def has_permission(self, request, view):
        return (isinstance(request.successful_authenticator, TokenAuthentication)
                and room_role(request.user) == 'edge')


class CanAccessPosts(BasePermission):
    """The Edge token can publish. Administrators can view the recorded photos."""

    def has_permission(self, request, view):
        if view.action == 'create':
            return IsEdge().has_permission(request, view)
        return room_role(request.user) == 'admin'


class IsAuthorOrReadOnly(BasePermission):
    """For permitted callers, only the author may change an existing post."""
    def has_object_permission(self, request, view, obj):
        return request.method in SAFE_METHODS or obj.author_id == request.user.pk
