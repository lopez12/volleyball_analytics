"""Greedy player tracking keeps identities through short gaps."""

from video_ai.tracking import track_players


def _box(x, y=300.0):
    return [x, y, x + 40.0, y + 120.0, 0.9, 0.0]


def test_tracks_survive_a_short_occlusion_and_stay_apart():
    frames = []
    for i in range(10):
        boxes = [_box(100.0 + 3 * i), _box(600.0 - 3 * i)]
        if 3 <= i <= 5:
            boxes = boxes[1:]
        frames.append({'f': i, 'p': boxes})
    tracks = track_players(frames)
    assert len(tracks) == 2
    assert frames[0]['tid'] == frames[9]['tid'] == [0, 1]
    assert frames[4]['tid'] == [1]
