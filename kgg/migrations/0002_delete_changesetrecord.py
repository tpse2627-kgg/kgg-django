from django.db import migrations


class Migration(migrations.Migration):
    """The history moved from this table to the graph store (#26). Old rows are not kept."""

    dependencies = [("kgg", "0001_initial")]

    operations = [migrations.DeleteModel(name="ChangesetRecord")]
