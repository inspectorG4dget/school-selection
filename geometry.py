"""Spatial helpers on lat/lon shapely geometries: containment, neighbour detection and distances."""
import math

import shapely
import shapely.geometry

METERS_PER_DEGREE = 111_000  # ~1 degree of latitude; longitude degrees are ~25% shorter at NYC, fine for a tolerance


def toShapes(features):
    """Convert GeoJSON features to shapely geometries (same order); invalid rings are repaired with make_valid."""
    return [shapely.make_valid(shapely.geometry.shape(f["geometry"])) for f in features]


def containing(shapes, lat, lon):
    """Return the index of the first shape containing the point, or None if no shape does."""
    point = shapely.geometry.Point(lon, lat)
    return next((i for i, s in enumerate(shapes) if s.covers(point)), None)


def neighbors(shapes, shape, toleranceMeters=10):
    """
    Find the shapes sharing a vertex or edge with shape, allowing for slivers between independently drawn boundaries.
    :param shapes: list of shapely geometries. candidates
    :param shape: shapely geometry. the reference polygon
    :param toleranceMeters: float. how far apart two boundaries may be and still count as touching
    :return: set of int. indices into shapes; the reference's own pieces are included, callers drop them
    """
    grown = shape.buffer(toleranceMeters / METERS_PER_DEGREE)
    return {int(i) for i in shapely.STRtree(shapes).query(grown, predicate="intersects")}


def meters(lat1, lon1, lat2, lon2):
    """Approximate distance in metres between two points (equirectangular, ample within a city)."""
    return math.hypot(lat2 - lat1, (lon2 - lon1) * math.cos(math.radians(lat1))) * METERS_PER_DEGREE


def index(points):
    """STRtree over points (sequences starting with lat, lon), for near."""
    return shapely.STRtree([shapely.geometry.Point(p[1], p[0]) for p in points])


def near(points, tree, lat, lon, radius):
    """
    The points within radius metres of a point.
    :param points: list of sequences. each starts with the point's lat, lon
    :param tree: shapely.STRtree. from index(points)
    :param lat: float. latitude of the centre
    :param lon: float. longitude of the centre
    :param radius: float. metres
    :return: list of int. indices into points
    """
    reach = radius / METERS_PER_DEGREE / math.cos(math.radians(lat))  # degrees of longitude, wider than of latitude
    return [int(i) for i in tree.query(shapely.geometry.Point(lon, lat).buffer(reach))
            if meters(lat, lon, points[i][0], points[i][1]) <= radius]


def districtOf(shapes, districtShapes, districtNumbers):
    """Return, for each shape, the number of the district containing its representative point (None if outside)."""
    answer = [None] * len(shapes)
    points = [s.representative_point() for s in shapes]
    for p, d in zip(*shapely.STRtree(districtShapes).query(points, predicate="within")):  # (point index, district index)
        answer[p] = districtNumbers[d]
    return answer
