from django.db import models


class FuelStation(models.Model):
    """A truck stop from the OPIS price file, geocoded to its city's coordinates."""

    opis_id = models.PositiveIntegerField(unique=True)
    name = models.CharField(max_length=128)
    address = models.CharField(max_length=255)
    city = models.CharField(max_length=64)
    state = models.CharField(max_length=2, db_index=True)
    rack_id = models.PositiveIntegerField(null=True)
    price = models.DecimalField(max_digits=7, decimal_places=4, help_text="Retail price, USD per gallon")
    lat = models.FloatField()
    lon = models.FloatField()

    class Meta:
        ordering = ["price"]

    def __str__(self):
        return f"{self.name} ({self.city}, {self.state}) ${self.price}"
