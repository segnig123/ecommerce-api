"""Invalidate cached product lists on any model save or delete (API or admin).

QuerySet.update() sends no signals, so stock changes in checkout and
cancellation call invalidate_product_cache() themselves.
"""

from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from .cache import invalidate_product_cache
from .models import Category, Product


@receiver([post_save, post_delete], sender=Product)
@receiver([post_save, post_delete], sender=Category)
def product_data_changed(sender, **kwargs):
    invalidate_product_cache()
