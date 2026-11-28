"""Unit tests for geometry: containment, neighbour tolerance and zone-to-district assignment."""
import shapely.geometry

import geometry

SQUARE = 0.01  # degrees, ~1 km


def square(x, y):
    """A SQUARE-sized box with its lower-left corner at (x, y)."""
    return shapely.geometry.box(x, y, x + SQUARE, y + SQUARE)


def testContaining():
    """Points are matched to the shape covering them; outside points give None."""
    shapes = [square(0, 0), square(SQUARE, 0)]
    assert geometry.containing(shapes, 0.005, 0.015) == 1
    assert geometry.containing(shapes, 0.5, 0.5) is None


def testNeighborsEdgeVertexAndSliver():
    """Edge- and vertex-sharing shapes are neighbours, a 5 m sliver is bridged by 10 m tolerance, 200 m is not."""
    me = square(0, 0)
    shapes = [me, square(SQUARE, 0), square(SQUARE, SQUARE), square(0, SQUARE + 5 / geometry.METERS_PER_DEGREE),
              square(-SQUARE - 200 / geometry.METERS_PER_DEGREE, 0)]  # 5 m above, 200 m to the left
    assert geometry.neighbors(shapes, me, 10) == {0, 1, 2, 3}
    assert geometry.neighbors(shapes, me, 0) == {0, 1, 2}


def testDistrictOf():
    """Each zone is assigned the district containing its representative point."""
    districts = [square(0, 0), square(SQUARE, 0)]
    zones = [shapely.geometry.box(0.011, 0.001, 0.012, 0.002), shapely.geometry.box(5, 5, 6, 6)]
    assert geometry.districtOf(zones, districts, [13, 17]) == [17, None]
