from django.contrib.postgres.operations import BtreeGistExtension
from django.db import migrations


class Migration(migrations.Migration):
    """Turn on Postgres's btree_gist extension.

    The reservation overlap rule is an exclusion constraint, which Postgres
    enforces with a GiST index. GiST knows how to compare time ranges (&&)
    but not plain numbers (=) such as table_id. btree_gist adds that, so one
    index can check "same table AND overlapping time" together.

    Runs as "CREATE EXTENSION IF NOT EXISTS btree_gist". It is a trusted
    extension (Postgres 13+), so the database owner may create it.
    """

    initial = True

    dependencies = []

    operations = [BtreeGistExtension()]
