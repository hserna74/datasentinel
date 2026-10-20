"""Build metadata embedded in the Docker image by CI."""

import os


def get_build_info():
    """Return stable, display-friendly metadata for this running build."""
    number = os.getenv("DATASENTINEL_BUILD_NUMBER", "").strip() or "Desconocida"
    commit = os.getenv("DATASENTINEL_BUILD_COMMIT", "").strip()
    build_date = os.getenv("DATASENTINEL_BUILD_DATE", "").strip()

    if not commit or commit.lower() == "unknown":
        commit = "unknown"
    else:
        commit = commit[:7]

    if not build_date or build_date.lower() == "unknown":
        build_date = "unknown"

    if number.lower() == "unknown":
        number = "Desconocida"

    return {"number": number, "commit": commit, "date": build_date}
