# WriterAgent - slide animation tools against a live Impress document.
from __future__ import annotations

from com.sun.star.awt import Point, Size

from plugin.draw.animations import SlideAnimationAdd, SlideAnimationClear, SlideAnimationGet, SlideAnimationMove, SlideAnimationSetTiming
from plugin.framework.tool import ToolContext
from plugin.testing_runner import native_test
from plugin.tests.testing_utils import with_native_doc


@native_test
@with_native_doc("impress", reuse=False)
def test_slide_animation_motion_and_color_uno(ctx, doc):
    page = doc.getDrawPages().getByIndex(0)
    shape = doc.createInstance("com.sun.star.drawing.RectangleShape")
    shape.setPosition(Point(1000, 1000))
    shape.setSize(Size(3000, 2000))
    shape.setPropertyValue("Name", "AnimRect")
    page.add(shape)
    tctx = ToolContext(doc=doc, ctx=ctx, doc_type="impress", services=None, caller="test")

    missing_path = SlideAnimationAdd().execute(tctx, shape="AnimRect", page=0, effect="motion")
    assert missing_path["status"] == "error", missing_path
    missing_color = SlideAnimationAdd().execute(tctx, shape="AnimRect", page=0, effect="color", color_from="#FF0000")
    assert missing_color["status"] == "error", missing_color

    motion = SlideAnimationAdd().execute(tctx, shape="AnimRect", page=0, effect="motion", path="M 0 0 L 0.5 0", by_x=500, by_y=-250, duration_s=2.0)
    assert motion["status"] == "ok", motion
    color = SlideAnimationAdd().execute(tctx, shape="AnimRect", page=0, effect="color", color_from="#FF0000", color_to="#0000FF", duration_s=1.5)
    assert color["status"] == "ok", color

    tree = SlideAnimationGet().execute(tctx, page=0)
    sequence = tree["animation"]["children"][0]
    assert sequence["type"] == "SequenceTimeContainer", tree
    motion_leaf = sequence["children"][0]["children"][0]
    assert motion_leaf["type"] == "AnimateMotion", motion_leaf
    assert motion_leaf["path"] == "M 0 0 L 0.5 0" and motion_leaf["by"] == {"x": 500, "y": -250}, motion_leaf
    assert motion_leaf["target"] == "AnimRect" and motion_leaf["duration"] == 2.0, motion_leaf
    color_leaf = sequence["children"][1]["children"][0]
    assert color_leaf["type"] == "AnimateColor", color_leaf
    assert color_leaf["attribute_name"] == "FillColor" and color_leaf["from"] == 0xFF0000 and color_leaf["to"] == 0x0000FF, color_leaf


@native_test
@with_native_doc("impress", reuse=False)
def test_slide_animation_transform_effects_uno(ctx, doc):
    page = doc.getDrawPages().getByIndex(0)
    shape = doc.createInstance("com.sun.star.drawing.RectangleShape")
    shape.setPosition(Point(1000, 1000))
    shape.setSize(Size(3000, 2000))
    shape.setPropertyValue("Name", "AnimRect")
    page.add(shape)
    tctx = ToolContext(doc=doc, ctx=ctx, doc_type="impress", services=None, caller="test")

    missing = SlideAnimationAdd().execute(tctx, shape="AnimRect", page=0, effect="scale", to_x=1.5)
    assert missing["status"] == "error", missing

    scaled = SlideAnimationAdd().execute(tctx, shape="AnimRect", page=0, effect="scale", to_x=1.5, to_y=0.5, duration_s=1.0)
    assert scaled["status"] == "ok", scaled
    rotated = SlideAnimationAdd().execute(tctx, shape="AnimRect", page=0, effect="rotate", rotation_degrees=90, duration_s=1.0)
    assert rotated["status"] == "ok", rotated

    tree = SlideAnimationGet().execute(tctx, page=0)
    sequence = tree["animation"]["children"][0]
    scale_leaf = sequence["children"][0]["children"][0]
    assert scale_leaf["type"] == "AnimateTransform" and scale_leaf["transform_type"] == 1, scale_leaf
    assert tuple(scale_leaf["to"]) == (1.5, 0.5), scale_leaf
    rotate_leaf = sequence["children"][1]["children"][0]
    assert rotate_leaf["type"] == "AnimateTransform" and rotate_leaf["transform_type"] == 2, rotate_leaf
    assert rotate_leaf["by"] == 90.0, rotate_leaf


@native_test
@with_native_doc("impress", reuse=False)
def test_slide_animation_transition_command_audio_uno(ctx, doc):
    page = doc.getDrawPages().getByIndex(0)
    shape = doc.createInstance("com.sun.star.drawing.RectangleShape")
    shape.setPosition(Point(1000, 1000))
    shape.setSize(Size(3000, 2000))
    shape.setPropertyValue("Name", "AnimRect")
    page.add(shape)
    tctx = ToolContext(doc=doc, ctx=ctx, doc_type="impress", services=None, caller="test")

    bad_transition = SlideAnimationAdd().execute(tctx, shape="AnimRect", page=0, effect="transition")
    assert bad_transition["status"] == "error", bad_transition
    bad_audio = SlideAnimationAdd().execute(tctx, page=0, effect="audio")
    assert bad_audio["status"] == "error", bad_audio
    bad_command = SlideAnimationAdd().execute(tctx, shape="AnimRect", page=0, effect="command", command="custom")
    assert bad_command["status"] == "error", bad_command

    transition = SlideAnimationAdd().execute(tctx, shape="AnimRect", page=0, effect="transition", transition="fade", mode="out", duration_s=1.0)
    assert transition["status"] == "ok", transition
    command = SlideAnimationAdd().execute(tctx, shape="AnimRect", page=0, effect="command", command="play")
    assert command["status"] == "ok", command
    audio = SlideAnimationAdd().execute(tctx, page=0, effect="audio", source="/tmp/anim_probe.wav")
    assert audio["status"] == "ok", audio

    tree = SlideAnimationGet().execute(tctx, page=0)
    sequence = tree["animation"]["children"][0]
    transition_leaf = sequence["children"][0]["children"][0]
    assert transition_leaf["type"] == "TransitionFilter" and transition_leaf["transition"] == 37, transition_leaf
    assert transition_leaf["mode"] is False and transition_leaf["target"] == "AnimRect", transition_leaf
    command_leaf = sequence["children"][1]["children"][0]
    assert command_leaf["type"] == "Command" and command_leaf["command"] == 2, command_leaf
    audio_leaf = sequence["children"][2]["children"][0]
    assert audio_leaf["type"] == "Audio" and audio_leaf["source"] == "file:///tmp/anim_probe.wav", audio_leaf


@native_test
@with_native_doc("impress", reuse=False)
def test_slide_animation_timing_triggers_and_order_uno(ctx, doc):
    page = doc.getDrawPages().getByIndex(0)
    tctx = ToolContext(doc=doc, ctx=ctx, doc_type="impress", services=None, caller="test")
    names = []
    for i in range(2):
        shape = doc.createInstance("com.sun.star.drawing.RectangleShape")
        shape.setPosition(Point(1000 * (i + 1), 1000))
        shape.setSize(Size(2000, 1500))
        shape.setPropertyValue("Name", f"TimingRect{i}")
        page.add(shape)
        names.append(f"TimingRect{i}")

    first = SlideAnimationAdd().execute(tctx, shape=names[0], page=0, effect="fade_in", duration_s=1.0, repeat_count=2, accelerate=0.5)
    assert first["status"] == "ok", first
    # with_previous joins the first click step; after_previous starts at its current end (1.0s).
    joined = SlideAnimationAdd().execute(tctx, shape=names[1], page=0, effect="appear", start="with_previous")
    assert joined["status"] == "ok", joined
    after = SlideAnimationAdd().execute(tctx, shape=names[1], page=0, effect="fade_out", duration_s=0.5, start="after_previous")
    assert after["status"] == "ok", after
    second_step = SlideAnimationAdd().execute(tctx, shape=names[1], page=0, effect="appear")
    assert second_step["status"] == "ok", second_step

    tree = SlideAnimationGet().execute(tctx, page=0)
    sequence = tree["animation"]["children"][0]
    assert len(sequence["children"]) == 2, tree
    leaves = sequence["children"][0]["children"]
    assert [leaf["type"] for leaf in leaves] == ["AnimateSet", "AnimateSet", "AnimateSet"], leaves
    assert leaves[0]["repeat_count"] == 2 and leaves[0]["acceleration"] == 0.5, leaves[0]
    assert leaves[2]["begin"] == 1.0, leaves[2]

    moved = SlideAnimationMove().execute(tctx, page=0, from_index=1, to_index=0)
    assert moved["status"] == "ok", moved
    tree2 = SlideAnimationGet().execute(tctx, page=0)
    sequence2 = tree2["animation"]["children"][0]
    assert sequence2["children"][0]["children"][0]["target"] == names[1], tree2
    assert sequence2["children"][1]["children"][0]["target"] == names[0], tree2

    retimed = SlideAnimationSetTiming().execute(tctx, page=0, step=1, effect=0, duration_s=2.5, begin_s=0.25)
    assert retimed["status"] == "ok" and retimed["timing"] == {"duration_s": 2.5, "begin_s": 0.25}, retimed
    oob = SlideAnimationMove().execute(tctx, page=0, from_index=0, to_index=9)
    assert oob["status"] == "error", oob


@native_test
@with_native_doc("impress", reuse=False)
def test_slide_animation_add_get_clear(ctx, doc):
    page = doc.getDrawPages().getByIndex(0)
    shape = doc.createInstance("com.sun.star.drawing.RectangleShape")
    shape.setPosition(Point(1000, 1000))
    shape.setSize(Size(3000, 2000))
    shape.setPropertyValue("Name", "AnimRect")
    page.add(shape)
    tctx = ToolContext(doc=doc, ctx=ctx, doc_type="impress", services=None, caller="test")

    added = SlideAnimationAdd().execute(tctx, shape="AnimRect", page=0, effect="fade_in", duration_s=1.0)
    assert added["status"] == "ok", added

    tree = SlideAnimationGet().execute(tctx, page=0)
    assert tree["status"] == "ok", tree
    animation = tree["animation"]
    assert animation["type"] == "ParallelTimeContainer"
    leaf = animation["children"][0]["children"][0]["children"][0]
    assert leaf["type"] == "AnimateSet"
    assert leaf["attribute_name"] == "Opacity"
    assert leaf["from"] == 0.0 and leaf["to"] == 1.0
    assert leaf["duration"] == 1.0
    assert leaf["target"] == "AnimRect"

    cleared = SlideAnimationClear().execute(tctx, page=0)
    assert cleared["status"] == "ok", cleared
    assert cleared["removed"] == 1
    after = SlideAnimationGet().execute(tctx, page=0)
    assert "children" not in after["animation"]
