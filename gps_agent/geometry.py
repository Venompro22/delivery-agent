"""Small numpy helpers for GPS points [(t, lat, lng, accuracy)], in metres."""
from __future__ import annotations

import numpy as np

R = 6371000.0


def dist_m(lat1, lng1, lat2, lng2):
    """Great-circle distance in metres (works on numbers or numpy arrays)."""
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dp, dl = p2 - p1, np.radians(np.asarray(lng2) - np.asarray(lng1))
    h = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * R * np.arcsin(np.sqrt(np.minimum(h, 1.0)))


def columns(points):
    """(t, lat, lng, acc) numpy arrays; a missing accuracy becomes nan."""
    if not points:
        e = np.array([])
        return e, e, e, e
    a = np.array([(p[0], p[1], p[2], np.nan if p[3] is None else p[3]) for p in points], dtype=float)
    return a[:, 0], a[:, 1], a[:, 2], a[:, 3]


def path_m(points) -> float:
    """Length of the path through the points."""
    _, lat, lng, _ = columns(points)
    return float(dist_m(lat[:-1], lng[:-1], lat[1:], lng[1:]).sum()) if len(lat) > 1 else 0.0


def local_xy(lat, lng):
    """Flat x/y in metres around the first point (fine for a few km)."""
    x = np.radians(lng - lng[0]) * R * np.cos(np.radians(lat[0]))
    y = np.radians(lat - lat[0]) * R
    return x, y
