import csv
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from fuel.models import FuelStation
from fuel.services.geo import US_STATES, lookup_city


class Command(BaseCommand):
    help = "Load the OPIS fuel price CSV, geocode each stop to its city (offline), and store it."

    def add_arguments(self, parser):
        parser.add_argument("--csv", default=settings.FUEL_PRICES_CSV)

    def handle(self, *args, **opts):
        csv_path = opts["csv"]
        stations, skipped_foreign, unmatched = {}, 0, set()
        with open(csv_path, newline="") as f:
            for row in csv.DictReader(f):
                state = row["State"].strip().upper()
                if state not in US_STATES:
                    skipped_foreign += 1  # Canadian stops: the route is USA-only
                    continue
                coords = lookup_city(row["City"], state)
                if coords is None:
                    unmatched.add(f"{row['City'].strip()}, {state}")
                    continue
                opis_id = int(row["OPIS Truckstop ID"])
                price = Decimal(row["Retail Price"]).quantize(Decimal("0.0001"))
                # The file repeats some IDs (same stop, different listings); keep the cheapest.
                if opis_id in stations and stations[opis_id].price <= price:
                    continue
                stations[opis_id] = FuelStation(
                    opis_id=opis_id,
                    name=row["Truckstop Name"].strip(),
                    address=row["Address"].strip(),
                    city=row["City"].strip(),
                    state=state,
                    rack_id=int(row["Rack ID"]) if row["Rack ID"].strip() else None,
                    price=price,
                    lat=coords[0],
                    lon=coords[1],
                )
        with transaction.atomic():
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create(stations.values(), batch_size=1000)
        self.stdout.write(self.style.SUCCESS(
            f"Imported {len(stations)} stations. Skipped {skipped_foreign} non-US rows; "
            f"{len(unmatched)} US towns not in the gazetteer."
        ))
