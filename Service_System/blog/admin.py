from django.contrib import admin
from .models import Post, Reservation

admin.site.register(Post)


@admin.register(Reservation)
class ReservationAdmin(admin.ModelAdmin):
    list_display = ('room', 'user', 'starts_at', 'ends_at')
    list_select_related = ('user',)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'user':
            kwargs['queryset'] = db_field.remote_field.model.objects.filter(
                is_active=True, is_staff=False,
            ).exclude(groups__name='edge')
        return super().formfield_for_foreignkey(db_field, request, **kwargs)
