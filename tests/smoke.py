"""Small cross-format regression sample. Run with PYTHONPATH=src .venv/bin/python -sB tests/smoke.py."""
import unittest

CASES = [
    'test_files.FileReaderTests.test_ranges_default_and_reuse',
    'test_files.FileReaderTests.test_annotation_coordinates_follow_rotated_page',
    'test_files.FileReaderTests.test_png_and_exif_jpeg',
    'test_files.FileReaderTests.test_targeted_ocr_and_source_coordinates',
    'test_files.FileReaderTests.test_repeat_avoids_rehash_and_decode',
    'test_files.FileReaderTests.test_mid_read_change_rolls_back',
    'test_reliability.Reliability.test_directory_loss_preserves_events_and_pdf',
    'test_reliability.Reliability.test_placeholder_after_plan',
    'test_reliability.Reliability.test_inspect_fetch_and_highlight',
    'test_sketch.SketchTests.test_ink_layer_and_swept_erase',
]


if __name__ == '__main__':
    suite = unittest.defaultTestLoader.loadTestsFromNames(CASES)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
