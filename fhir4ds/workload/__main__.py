"""``python -m fhir4ds.workload`` runs the ``fhir4ds workload`` command."""

import sys

from fhir4ds.cli.workload import main

if __name__ == "__main__":
    sys.exit(main())
