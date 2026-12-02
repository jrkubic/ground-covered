import numpy as np
import pytest

from groundcovered.geo import LocalFrame, metres_per_degree, decode_polyline, encode_polyline, haversine_m, simplify

GOOGLE_EXAMPLE = "_p~iF~ps|U_ulLnnqC_mqNvxq`@"
GOOGLE_POINTS = [(38.5, -120.2), (40.7, -120.95), (43.252, -126.453)]


def test_decode_reference_polyline():
    assert decode_polyline(GOOGLE_EXAMPLE) == pytest.approx(GOOGLE_POINTS)


def test_encode_reference_polyline():
    assert encode_polyline(GOOGLE_POINTS) == GOOGLE_EXAMPLE


def test_decode_empty():
    assert decode_polyline("") == []


def test_local_frame_round_trip_is_sub_millimetre():
    f = LocalFrame(45.5190, -122.6790)
    lat = np.array([45.5190, 45.80, 45.70])
    lon = np.array([-122.6790, -122.95, -123.10])
    x, y = f.to_xy(lat, lon)
    lat2, lon2 = f.to_latlon(x, y)
    assert np.max(np.abs(lat2 - lat)) * 111000 < 1e-3
    assert np.max(np.abs(lon2 - lon)) * 111000 < 1e-3


def test_metres_per_degree_matches_wgs84_tables():
    # Published WGS84 values at 40 degrees latitude.
    lon_m, lat_m = metres_per_degree(40.0)
    assert lat_m == pytest.approx(111034.6, abs=1)
    assert lon_m == pytest.approx(85394.3, abs=1)


def test_local_frame_scale_close_to_sphere():
    f = LocalFrame(45.5, -122.7)
    x, y = f.to_xy(45.51, -122.69)
    planar = float(np.hypot(x, y))
    assert planar == pytest.approx(haversine_m(45.5, -122.7, 45.51, -122.69), rel=5e-3)


def test_one_degree_latitude():
    assert haversine_m(0, 0, 1, 0) == pytest.approx(111195, rel=1e-3)


def test_simplify_keeps_endpoints_and_drops_collinear():
    pts = np.array([[0, 0], [1, 0.001], [2, 0], [3, 0], [3, 5]], dtype=float)
    out = simplify(pts, tol=0.1)
    assert out[0].tolist() == [0, 0] and out[-1].tolist() == [3, 5]
    assert len(out) == 3


def test_simplify_short_input_untouched():
    pts = np.array([[0, 0], [1, 1]], dtype=float)
    assert simplify(pts, 1.0).tolist() == pts.tolist()
