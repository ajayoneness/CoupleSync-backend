from django.conf import settings
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import Profile


@receiver(post_save, sender=settings.AUTH_USER_MODEL)
def ensure_profile(sender, instance, created, **kwargs):
    """Guarantee every User has a Profile.

    Registration creates the Profile explicitly (with a real display_name);
    this is a safety net for users made via admin / createsuperuser, falling
    back to the username as display_name.
    """
    if created and not Profile.objects.filter(user=instance).exists():
        Profile.objects.create(user=instance, display_name=instance.username)
