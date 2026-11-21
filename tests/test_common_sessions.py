from common.sessions import is_camera_name, is_camera_slot


def slot(clip, slot_id="w1"):
    return {"id": slot_id, "clip": clip, "in_s": 0.0, "out_s": 1.0}


def test_phone_clip_names_are_camera_names():
    assert is_camera_name("IMG_20260101_100000.mp4") is True
    assert is_camera_name("VID_20260101_100000.mp4") is True
    assert is_camera_name("camera 2026-01-01 10-00-00.mp4") is True
    assert is_camera_name("2026-01-01 10-00-00.mp4") is False
    assert is_camera_name("notes.mp4") is False


def test_a_single_phone_clip_is_a_camera():
    camera = slot("IMG_20260101_100000.mp4")
    assert is_camera_slot(camera, {"video": [camera]}) is True


def test_the_first_of_a_pair_is_the_screen_and_the_second_is_the_camera():
    screen = slot("2026-01-01 10-00-00.mp4")
    camera = slot("IMG_20260101_100000.mp4")
    document = {"video": [screen, camera]}
    assert is_camera_slot(screen, document) is False
    assert is_camera_slot(camera, document) is True


def test_a_camera_prefixed_slot_is_a_camera_even_alone():
    camera = slot("camera 2026-01-01 10-00-00.mp4")
    assert is_camera_slot(camera, {"video": [camera]}) is True


def test_the_camera_prefix_wins_over_the_pair_position():
    camera = slot("camera 2026-01-01 10-00-00.mp4")
    screen = slot("2026-01-01 10-00-00.mp4")
    document = {"video": [camera, screen]}
    assert is_camera_slot(camera, document) is True


def test_a_slot_not_in_the_document_is_a_camera():
    document = {"video": [slot("2026-01-01 10-00-00.mp4")]}
    assert is_camera_slot(slot("IMG_20260101_100000.mp4"), document) is True
