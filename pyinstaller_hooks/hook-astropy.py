"""Freeze the FITS, WCS and coordinate runtime used by StarTrail.

Scanning all of Astropy imports its optional plotting/test packages during
analysis. In Astropy 8, importing wcsaxes can raise pytest's Skipped when
matplotlib is absent, aborting the upstream hook even for a FITS-only app.
"""
from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

datas = collect_data_files("astropy", excludes=["**/tests/**"])
datas += collect_data_files(
    "astropy", include_py_files=True, includes=["**/*_parsetab.py", "**/*_lextab.py"]
)
datas += copy_metadata("astropy") + copy_metadata("numpy")


def runtime_module(name):
    return not {"tests", "setup_package"}.intersection(name.split("."))


hiddenimports = ["numpy.lib.recfunctions", "astropy_iers_data"]
for namespace in ("astropy.constants", "astropy.io.fits", "astropy.wcs", "astropy.coordinates", "astropy.units",
                  "astropy.time", "astropy.utils.iers"):
    hiddenimports.extend(collect_submodules(namespace, filter=runtime_module))


# WCS._as_mpl_axes imports the optional plotting package on demand. Suppress
# its static graph edge as well, so binary analysis cannot import wcsaxes.
excludedimports = ["astropy.visualization"]
