"""Diagnostic image quality of DX/CR exposures, from the processed images (see docs/image-quality.md).

The images come from the PACS (already received during the normal sync for devices without a
dose report, or fetched on request), are kept one day in ``data_dir/imagecache``, and are scored
by a separate process (``dozimetrix iq``), never in the serialised ingest path. Pixel work needs
the optional extra ``dozimetrix[imagequality]`` (numpy); without it the reason is stored.
"""
