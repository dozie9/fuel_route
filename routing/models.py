from django.db import models


class FuelStation(models.Model):
    truckstop_id = models.IntegerField()
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=255, blank=True)
    city = models.CharField(max_length=100)
    state = models.CharField(max_length=2)
    retail_price = models.FloatField()
    lat = models.FloatField(null=True, blank=True)
    lng = models.FloatField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=['lat', 'lng']),
            models.Index(fields=['state']),
        ]

    def __str__(self):
        return f"{self.name} ({self.city}, {self.state}) — ${self.retail_price:.3f}"
