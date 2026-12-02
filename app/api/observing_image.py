"""FITS/WCS image coordinates, local-star overlay and live reference registration."""

from dataclasses import dataclass
from pathlib import Path

import numpy as np


@dataclass
class SolvedImage:
    pixels: np.ndarray
    shape: tuple
    wcs: object
    center: tuple
    stars: list
    filename: str

    def sky_at(self, fx, fy):
        h, w = self.shape
        point = self.wcs.pixel_to_world(fx * w - 0.5, h - 0.5 - fy * h).icrs
        if not np.isfinite([point.ra.deg, point.dec.deg]).all():
            raise ValueError("所选像素在此 WCS 的有效天区之外")
        return float(point.ra.deg), float(point.dec.deg)

    def marks(self, coords):
        from astropy import units as u
        from astropy.coordinates import SkyCoord
        xy = self.wcs.world_to_pixel(
            SkyCoord([c[1] for c in coords] * u.deg, [c[2] for c in coords] * u.deg))
        h, w = self.shape
        ph, pw = self.pixels.shape
        out = []
        for (name, _, _), x, y in zip(coords, *xy):
            if -0.5 <= x < w - 0.5 and -0.5 <= y < h - 0.5:
                out.append((name, (x + 0.5) * pw / w - 0.5, (h - 0.5 - y) * ph / h - 0.5))
        return out


def open_solved_image(path):
    from astropy.io import fits
    from astropy.wcs import WCS

    from app.api.astronomy_api import HYG_BY_MAG, _load_hyg_stars

    with fits.open(path, memmap=False) as hdus:
        for hdu in hdus:
            shape = getattr(hdu, "shape", None)
            if not shape or len(shape) != 2 or min(shape) < 2:
                continue
            wcs = WCS(hdu.header, fobj=hdus, relax=True)
            if not wcs.has_celestial:
                continue
            if shape[0] * shape[1] > 100_000_000:
                raise ValueError("单帧超过一亿像素，请先裁剪 FITS")
            wcs = wcs.celestial
            raw = hdu.data
            break
        else:
            raise ValueError("文件中没有带天球 WCS 的二维图像，请先对原始 FITS 做星场解算")
        h, w = raw.shape
        ratio = min(1.0, 1280 / max(h, w))
        # Remap just the displayed raster to avoid full-size float copies.
        ph, pw = max(2, round(h * ratio)), max(2, round(w * ratio))
        rows = np.minimum(h - 1, ((np.arange(ph) + 0.5) * h / ph).astype(int))[::-1]
        cols = np.minimum(w - 1, ((np.arange(pw) + 0.5) * w / pw).astype(int))
        preview = np.asarray(raw[np.ix_(rows, cols)], dtype=np.float32)
        valid = preview[np.isfinite(preview)]
        if not valid.size:
            raise ValueError("FITS 没有有效像素")
        lo, hi = np.percentile(valid, (1.0, 99.8))
        if hi <= lo:
            hi = float(np.max(valid))
        normalized = np.clip((np.nan_to_num(preview, nan=lo) - lo) / max(hi - lo, 1e-12), 0, 1)
        pixels = np.uint8(255 * np.arcsinh(8 * normalized) / np.arcsinh(8))
        c = wcs.pixel_to_world((w - 1) / 2, (h - 1) / 2).icrs
        if not np.isfinite([c.ra.deg, c.dec.deg]).all():
            raise ValueError("WCS 中心坐标无效")
        image = SolvedImage(
            pixels, (h, w), wcs, (float(c.ra.deg), float(c.dec.deg)), [], Path(path).name
        )
    _load_hyg_stars()
    # Restrict the candidate catalogue to a spherical cap around the entire image.
    corners = wcs.pixel_to_world([0, w - 1, 0, w - 1], [0, 0, h - 1, h - 1]).icrs
    radius = min(180, float(c.separation(corners).deg.max()) * 1.1 + 0.02)
    from math import cos, radians

    cra, cdec = image.center
    candidates = []
    for row in HYG_BY_MAG:
        ra, dec = row["ra"], row["dec"]
        if abs(dec - cdec) > radius:
            continue
        ra_diff = abs((ra - cra + 180) % 360 - 180)
        if ra_diff * max(0.0, cos(radians(min(90, abs(cdec) + radius)))) > radius * 1.1:
            continue
        candidates.append((row.get("n") or row.get("e") or str(row.get("hip", "")), ra, dec))
        if len(candidates) >= 2500:
            break
    if candidates:
        image.stars = image.marks(candidates)[:35]
    return image


class ReferenceMatcher:
    def __init__(self, image):
        import cv2

        self.image = image
        self.orb = cv2.ORB_create(nfeatures=2500, fastThreshold=5)
        self.references = [
            self.orb.detectAndCompute(sample, None)
            for sample in (image.pixels, cv2.flip(image.pixels, 1))
        ]
        self.parity = 0

    def register(self, gray):
        keys, desc = self.orb.detectAndCompute(gray, None)
        if desc is None or len(desc) < 12:
            return None
        for parity in (self.parity, 1 - self.parity):
            reference_keys, reference_desc = self.references[parity]
            if reference_desc is not None:
                solution = self._solve(reference_keys, reference_desc, keys, desc, parity, gray.size)
                if solution is not None:
                    self.parity = parity
                    return solution
        return None

    def _solve(self, reference_keys, reference_desc, keys, desc, parity, frame_area):
        import cv2

        pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(reference_desc, desc, k=2)
        # Each current-frame keypoint can support at most one correspondence.
        unique = {}
        for pair in pairs:
            if len(pair) == 2:
                first, second = pair
                if first.distance < 0.70 * second.distance:
                    previous = unique.get(first.trainIdx)
                    if previous is None or first.distance < previous.distance:
                        unique[first.trainIdx] = first
        matches = list(unique.values())
        if len(matches) < 12:
            return None
        src = np.float32([reference_keys[m.queryIdx].pt for m in matches])
        if parity:
            src[:, 0] = self.image.pixels.shape[1] - 1 - src[:, 0]
        dst = np.float32([keys[m.trainIdx].pt for m in matches])
        matrix, mask = cv2.findHomography(src, dst, cv2.RANSAC, 2.5)
        if matrix is None or mask is None:
            return None
        keep = mask.ravel().astype(bool)
        count = int(keep.sum())
        if count < 12 or count < 0.65 * len(matches):
            return None
        hull = cv2.convexHull(src[keep])
        frame_hull = cv2.convexHull(dst[keep])
        if (cv2.contourArea(hull) < 0.05 * self.image.pixels.size
                or cv2.contourArea(frame_hull) < 0.05 * frame_area):
            return None
        pred = cv2.perspectiveTransform(src[keep, None, :], matrix)[:, 0, :]
        rms = float(np.sqrt(np.mean(np.sum((pred - dst[keep]) ** 2, axis=1))))
        if not np.isfinite(rms) or rms > 1.8:
            return None
        return matrix, hull, count, rms


def registered_marks(marks, solution, shape):
    import cv2

    matrix, hull, _, _ = solution
    out = []
    for name, x, y in marks:
        if cv2.pointPolygonTest(hull, (float(x), float(y)), False) < 0:
            continue
        px, py = cv2.perspectiveTransform(np.float32([[[x, y]]]), matrix)[0, 0]
        if 0 <= px < shape[1] and 0 <= py < shape[0]:
            out.append((name, float(px), float(py)))
    return out
