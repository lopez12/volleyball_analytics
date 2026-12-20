"""Optional, offline video-analysis pipeline (Video AI epic, issues #71-#74).

Nothing in the static-site build imports this package; ``tests/test_video_ai_layering.py``
enforces that. The modules here that only need the standard library (artifact contracts,
validators, rally sampling, evaluation and comparison tooling) run in the default CI. The
computer-vision steps will need the optional ``requirements-video.txt``.
"""

__version__ = '0.1.0'
