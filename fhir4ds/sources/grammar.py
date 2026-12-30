"""The Resource.id grammar shared by the loader and the raw-JSON adapter."""

from __future__ import annotations

#: FHIR R4 `Resource.id`: ``[A-Za-z0-9-.]{1,64}``. One definition for every
#: place a reference's id segment is matched (a regex string, unanchored).
R4_ID_PATTERN = r"[A-Za-z0-9\-.]{1,64}"
