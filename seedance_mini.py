"""Validate and compile independent 15-second Seedance Mini drama prompts."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


CLIP_SECONDS = 15
SECTIONS = (
    "任务类型", "参考图片绑定", "整体定位", "核心内容", "画面与剧情",
    "表演要求", "镜头要求", "光影要求", "声音要求", "禁止", "最终目标",
)
CLIP_ID = re.compile(r"EP\d{2,3}_S\d{2}(?:_[A-Z])?\Z")
ENTITY_ID = re.compile(r"[a-z][a-z0-9_-]{0,31}\Z")
LOCAL_LINK = re.compile(r"https?://|attachment://|file://|(?<![\w])(?:[a-z]:[\\/]|\\\\|/(?:Users|home|mnt|var|tmp)/)", re.IGNORECASE)
BAD_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
HAN = re.compile(r"[\u3400-\u9fff]")
WORD = re.compile(r"[A-Za-z0-9]+(?:['-][A-Za-z0-9]+)*")


class ProjectError(ValueError):
    """A project cannot be compiled as written."""


def require(condition, where, message):
    if not condition:
        raise ProjectError(f"{where} · {message}")


def fields(value, where, required, optional=()):
    require(isinstance(value, dict), where, "应为 JSON 对象")
    missing = set(required) - value.keys()
    extra = value.keys() - set(required) - set(optional)
    require(not missing, where, f"缺字段 {', '.join(sorted(missing))}")
    require(not extra, where, f"未知字段 {', '.join(sorted(extra))}")
    return value


def string(value, where):
    require(isinstance(value, str) and bool(value.strip()), where, "应为非空字符串")
    require(not LOCAL_LINK.search(value), where, "仅用图片文件名及画面描述，去掉本地绝对路径或链接")
    require(not re.search(r"(?m)^\s*【[^】]+】\s*$|(?m:^```)", value), where, "不要在字段里插入提示词栏目或代码块")
    return value.strip()


def strings(value, where):
    require(isinstance(value, list), where, "应为数组")
    return [string(item, f"{where}[{i}]") for i, item in enumerate(value)]


def integer(value, where, low, high):
    require(type(value) is int and low <= value <= high, where, f"应为 {low} 至 {high} 的整数")
    return value


def registry(value, where, required, optional=()):
    require(isinstance(value, dict), where, "应为按标识符索引的 JSON 对象")
    for key, item in value.items():
        require(bool(ENTITY_ID.fullmatch(key)), f"{where}.{key}", "标识符只用小写字母、数字、下划线或连字符，并以字母开头")
        fields(item, f"{where}.{key}", required, optional)
    return value


def reference(name, where, asset_dir):
    string(name, where)
    require(not BAD_FILENAME.search(name) and name == name.strip(), where, "只填写图片的裸文件名")
    require(Path(name).suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}, where, "支持 PNG、JPG、JPEG、WebP")
    if asset_dir is not None:
        require((asset_dir / name).is_file(), where, f"指定的资产目录里找不到 {name}")


def named_members(value, known, where):
    members = strings(value, where)
    require(len(members) == len(set(members)), where, "角色不能重复")
    for key in members:
        require(key in known, where, f"角色 {key} 未登记")
    return members


def inspect_state(value, where, cast, props):
    fields(value, where, ("cast", "props"))
    for kind, choices in (("cast", cast), ("props", props)):
        states = value[kind]
        require(isinstance(states, dict), f"{where}.{kind}", "应为 JSON 对象")
        for key, state in states.items():
            at = f"{where}.{kind}.{key}"
            require(key in choices, at, "未登记的标识符")
            if kind == "cast":
                string(state, at)
            else:
                fields(state, at, ("holder", "place", "condition"))
                require(state["holder"] is None or isinstance(state["holder"], str) and state["holder"] in cast,
                        at, "持有人应为已登记的角色或 null")
                for field in ("place", "condition"):
                    string(state[field], f"{at}.{field}")


def inspect_transition(clip, previous):
    at = f"{clip['id']}.transition"
    if previous is None:
        require("transition" not in clip, at, "第一段没有上一段")
        return
    require("transition" in clip, at, "记录接法和理由")
    transition = fields(clip["transition"], at, ("kind", "note"), ("prop_changes",))
    string(transition["note"], at)
    kind = transition["kind"]
    require(kind in ("continuous", "cut"), at, "kind 使用 continuous 或 cut")
    before, after = previous["exit"], clip["entry"]
    changes = transition.get("prop_changes", {})
    require(isinstance(changes, dict), at, "prop_changes 应为 JSON 对象")
    if kind == "continuous":
        require(clip["scene"] == previous["scene"] and clip["moment"] == previous["moment"], at, "换地点或时间应使用 cut")
        for key in before["cast"].keys() & after["cast"].keys():
            require(before["cast"][key] == after["cast"][key], at, f"角色 {key} 的上一段尾态与本段初态不一致")
        require(not changes, at, "连续接法不能跳过道具交接")
    common = before["props"].keys() & after["props"].keys()
    fields_to_match = ("holder", "place", "condition") if kind == "continuous" else ("holder", "condition")
    changed = {key for key in common if any(before["props"][key][field] != after["props"][key][field]
                                          for field in fields_to_match)}
    for key in sorted(changed):
        require(key in changes, at, f"道具 {key} 的状态变化需要衔接动作或解释")
    for key, reason in changes.items():
        require(key in changed, at, f"{key} 没有需要说明的变化")
        string(reason, f"{at}.prop_changes.{key}")


def inspect_project(project, asset_dir=None):
    """Raise ProjectError on invalid structure and return dialogue pacing warnings."""
    fields(project, "项目", ("version", "model", "title", "style", "cast", "scenes", "props", "clips"), ("end_card",))
    integer(project["version"], "version", 1, 1)
    require(project["model"] == "seedance-2.0-mini", "model", "使用 seedance-2.0-mini")
    for field in ("title", "style"):
        string(project[field], field)
    if asset_dir is not None:
        require(asset_dir.is_dir(), "--assets", "应为存在的目录")

    cast = registry(project["cast"], "cast", ("name", "height_cm", "appearance"), ("image", "voice"))
    scenes = registry(project["scenes"], "scenes", ("name", "layout"), ("image",))
    props = registry(project["props"], "props", ("name", "appearance"), ("image",))
    identities = {}
    for group, data in (("cast", cast), ("scenes", scenes), ("props", props)):
        for key, item in data.items():
            at = f"{group}.{key}"
            string(item["name"], at)
            string(item["layout"] if group == "scenes" else item["appearance"], at)
            if "image" in item:
                reference(item["image"], f"{at}.image", asset_dir)
                if group == "cast":
                    image_key = item["image"].casefold()
                    require(image_key not in identities, at, "同一张人物图不能分给两个角色")
                    identities[image_key] = key
            if group == "cast":
                integer(item["height_cm"], f"{at}.height_cm", 30, 260)
                if "voice" in item:
                    fields(item["voice"], f"{at}.voice", ("id", "description"))
                    for key_name in ("id", "description"):
                        string(item["voice"][key_name], f"{at}.voice.{key_name}")
    if "end_card" in project:
        card = fields(project["end_card"], "end_card", ("text", "seconds"))
        string(card["text"], "end_card.text")
        integer(card["seconds"], "end_card.seconds", 1, 30)

    clips = project["clips"]
    require(isinstance(clips, list) and bool(clips), "clips", "至少列一段")
    seen = set()
    previous = None
    warnings = []
    for i, clip in enumerate(clips):
        at = f"clips[{i}]"
        fields(clip, at, ("id", "scene", "moment", "goal", "light", "performance", "sound", "entry", "exit", "shots"),
               ("dialogue", "transition", "crowd", "signage", "opening"))
        clip_id = string(clip["id"], f"{at}.id")
        require(bool(CLIP_ID.fullmatch(clip_id)) and clip_id not in seen, at, "段号应类似 EP01_S01_A，且不得重复")
        seen.add(clip_id)
        for field in ("scene", "moment", "goal", "light", "performance", "sound"):
            string(clip[field], f"{clip_id}.{field}")
        require(clip["scene"] in scenes, clip_id, "场景未登记")
        if "crowd" in clip:
            string(clip["crowd"], f"{clip_id}.crowd")
        if "opening" in clip:
            opening = string(clip["opening"], f"{clip_id}.opening")
            require("\n" not in opening, f"{clip_id}.opening", "额外开场指令只占一行")
        strings(clip.get("signage", []), f"{clip_id}.signage")
        for field in ("entry", "exit"):
            inspect_state(clip[field], f"{clip_id}.{field}", cast, props)
        for kind in ("cast", "props"):
            require(clip["entry"][kind].keys() == clip["exit"][kind].keys(),
                    clip_id, f"段内 {kind} 的起止表须登记相同条目，未入场时写在画外")
        inspect_transition(clip, previous)
        warnings.extend(inspect_clips(clip, cast))
        previous = clip
    return warnings


def inspect_clips(clip, cast):
    clip_id = clip["id"]
    shots = clip["shots"]
    require(isinstance(shots, list) and bool(shots), clip_id, "至少列一个镜头")
    last = 0
    for i, shot in enumerate(shots):
        at = f"{clip_id}.shots[{i}]"
        fields(shot, at, ("start_ms", "end_ms", "visible", "camera", "action"))
        lower = integer(shot["start_ms"], at, 0, 14_999)
        upper = integer(shot["end_ms"], at, 1, 15_000)
        require(lower == last and upper > lower, at, "镜头时间窗须从 0 开始且连续、无重叠")
        last = upper
        for member in named_members(shot["visible"], cast, at):
            require(member in clip["entry"]["cast"], at, f"{member} 缺起止站位")
        for field in ("camera", "action"):
            string(shot[field], f"{at}.{field}")
    require(last == 15_000, clip_id, "末镜须止于 15000 ms")

    lines = clip.get("dialogue", [])
    require(isinstance(lines, list), f"{clip_id}.dialogue", "应为数组")
    warnings = []
    last = 0
    for i, line in enumerate(lines):
        at = f"{clip_id}.dialogue[{i}]"
        fields(line, at, ("start_ms", "end_ms", "speaker", "mode", "text", "delivery"))
        speaker = string(line["speaker"], at)
        require(speaker in cast and "voice" in cast[speaker], at, "说话人须登记固定声线")
        mode = line["mode"]
        require(mode in ("on-camera", "off-camera", "inner"), at, "发声方式无效")
        text = string(line["text"], at)
        require("\n" not in text, at, "每个对白窗只放一行")
        string(line["delivery"], at)
        lower = integer(line["start_ms"], at, 0, 14_999)
        upper = integer(line["end_ms"], at, 1, 15_000)
        require(lower >= last and upper > lower, at, "发声窗重叠或未按时间排序")
        last = upper
        for shot in shots:
            if upper <= shot["start_ms"] or lower >= shot["end_ms"] or mode == "inner":
                continue
            visible = speaker in shot["visible"]
            require(visible == (mode == "on-camera"), at, "发声方式与该时段出镜名单冲突")
        estimate = len(HAN.findall(text)) / 4 + len(WORD.findall(text)) / 3
        if estimate > (upper - lower) / 1000:
            warnings.append(f"{at} · 试读可能过快，建议增加换气时间或拆分片段")
    return warnings


def clock(ms):
    seconds, fraction = divmod(ms, 1000)
    return f"{seconds}.{fraction:03d}".rstrip("0").rstrip(".")


def window(item):
    return f"{clock(item['start_ms'])}—{clock(item['end_ms'])}秒"


def binding(item, description):
    prefix = f"{item['image']}＝" if "image" in item else ""
    return f"{prefix}{item['name']}。{description}"


def state_text(state, project):
    lines = [f"{project['cast'][key]['name']} · {value}" for key, value in state["cast"].items()]
    for key, value in state["props"].items():
        holder = value["holder"]
        owner = f"{project['cast'][holder]['name']}持有" if holder else "无持有人"
        lines.append(f"{project['props'][key]['name']} · {owner}，{value['place']}，{value['condition']}")
    return "\n".join(lines)


def sound_line(line, cast, pure):
    speaker = cast[line["speaker"]]
    name = speaker["name"]
    time = window(line)
    if pure:
        if line["mode"] == "on-camera":
            return f"{time} · {name}保留小幅自然唇颌动作，无可辨字音。{line['delivery']}"
        note = "画内人物保持闭口与自然呼吸" if line["mode"] == "inner" else "画内人物只听与反应"
        return f"{time} · {note}，只留现场声。"
    voice = speaker["voice"]
    mode = {"on-camera": "本人同期，听者闭口", "off-camera": "本人画外音，画内角色不陪嘴",
            "inner": "内心声，画内不做对白口型"}[line["mode"]]
    return f"{time} · {name}（{voice['id']}，{voice['description']}，{mode}，{line['delivery']}）：“{line['text']}”"


def render_clip(project, clip, pure=False):
    cast, props = project["cast"], project["props"]
    scene = project["scenes"][clip["scene"]]
    in_frame = dict.fromkeys(name for shot in clip["shots"] for name in shot["visible"])
    bindings = [binding(cast[key], f"站高 {cast[key]['height_cm']} cm。{cast[key]['appearance']}") for key in in_frame]
    bindings.append(binding(scene, scene["layout"]))
    bindings.extend(binding(props[key], props[key]["appearance"]) for key in clip["entry"]["props"])
    bindings.append("每张人物参考只绑定对应的一具身体与一张脸。")
    if clip.get("crowd"):
        bindings.append(f"背景人物 · {clip['crowd']}。独立面孔，主要取侧背，五官不复用具名角色。")

    picture = [f"起镜 · {clip['moment']}", state_text(clip["entry"], project)]
    camera = []
    for shot in clip["shots"]:
        names = "、".join(cast[key]["name"] for key in shot["visible"]) or "没有具名角色露脸"
        picture.append(f"{window(shot)} · {shot['action']}（{names}）")
        camera.append(f"{window(shot)} · {shot['camera']}")
    dialogue = clip.get("dialogue", [])
    audio = [clip["sound"]] + [sound_line(line, cast, pure) for line in dialogue]
    if not dialogue or pure:
        audio.append("仅保留现场声，画面不自动生成对白。")
    allowed = "、".join(clip.get("signage", []))
    text_rule = f"可读实物字仅限「{allowed}」，随实物透视与受光。" if allowed else "画面不出现可读文字。"
    values = (
        "Seedance 2.0 Mini。原生9:16竖屏，满画幅，连续15秒，像未经包装的实拍原片。",
        "\n".join(bindings), project["style"], clip["goal"], "\n".join(filter(None, picture)),
        clip["performance"], "\n".join(camera), clip["light"], "\n".join(audio),
        text_rule + "无字幕、CC、片名、角标、叠字、水印或参考图拼版。保留实地空间与道具归属。",
        state_text(clip["exit"], project) or "沿本段最后的实际动作结束。",
    )
    body = "\n\n".join(f"【{header}】\n{value}" for header, value in zip(SECTIONS, values)) + "\n"
    return f"{clip['opening'].strip()}\n{body}" if "opening" in clip else body


def markdown_blocks(title, clips, rendered):
    blocks = [f"# {title}", "每次复制一个完整的 15 秒块。"]
    blocks.extend(f"## {clip['id']}\n\n```text\n{rendered[clip['id']]}```" for clip in clips)
    return "\n\n".join(blocks) + "\n"


def srt_timestamp(seconds):
    minutes, second = divmod(seconds, 60)
    hour, minute = divmod(minutes, 60)
    return f"{hour:02}:{minute:02}:{second:02},000"


def make_outputs(project):
    outputs = {}
    clips = project["clips"]
    voiced = [clip for clip in clips if clip.get("dialogue")]
    regular = {clip["id"]: render_clip(project, clip) for clip in clips}
    pure = {clip["id"]: render_clip(project, clip, pure=True) for clip in voiced}
    for clip in clips:
        clip_id = clip["id"]
        for payload in (regular[clip_id], pure.get(clip_id, regular[clip_id])):
            require(not LOCAL_LINK.search(payload), clip_id, "生成正文含本地路径或链接")
        for line in clip.get("dialogue", []):
            text = line["text"]
            quoted = f"“{text}”"
            require(regular[clip_id].count(quoted) == sum(x["text"] == text for x in clip["dialogue"]),
                    clip_id, "对白仅在声音栏出现")
            require(quoted not in pure[clip_id] and (len(text) < 5 or text not in pure[clip_id]),
                    clip_id, "纯画面混入对白，请从动作、表演或衔接文本删去原句")
        outputs[f"{clip_id}.txt"] = regular[clip_id]
        if clip_id in pure:
            outputs[f"{clip_id}_纯画面.txt"] = pure[clip_id]
    if "end_card" in project:
        card = project["end_card"]
        require(all(card["text"] not in payload for payload in outputs.values()), "end_card", "片尾卡原句只用于后期")
        start = len(clips) * CLIP_SECONDS
        stop = start + card["seconds"]
        outputs["片尾黑底.srt"] = f"1\n{srt_timestamp(start)} --> {srt_timestamp(stop)}\n{card['text']}\n\n"
    outputs["正式提示词.md"] = markdown_blocks(project["title"], clips, regular)
    if voiced:
        outputs["纯画面备选.md"] = markdown_blocks(project["title"] + "｜纯画面", voiced, pure)
    cues = ["# 补录对白与时码", "时间轴是单段内的相对秒数。画外音和心声不要求画内口型。"]
    for clip in voiced:
        cues.append(f"## {clip['id']}\n\n" + "\n".join(f"- {sound_line(line, project['cast'], False)}" for line in clip["dialogue"]))
    outputs["补录对白与时码.md"] = "\n\n".join(cues) + "\n"
    audit = ["# 剪辑交接", "接点是供剪辑复核的动作状态。允许下一镜换景别。"]
    for clip in clips:
        note = clip.get("transition", {}).get("note", "开场建立")
        reasons = clip.get("transition", {}).get("prop_changes", {})
        changes = "".join(f"\n- {project['props'][key]['name']} · {reason}" for key, reason in reasons.items())
        audit.append(f"## {clip['id']}\n\n入段 · {note}{changes}\n\n尾态\n\n{state_text(clip['exit'], project)}")
    if "end_card" in project:
        audit.append(f"## 后期片尾\n\n正片后另接 {project['end_card']['seconds']} 秒纯黑，字幕使用独立 SRT。")
    outputs["剪辑交接.md"] = "\n\n".join(audit) + "\n"
    return outputs


def load_project(path):
    def no_duplicate(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, "JSON", f"字段 {key} 重复")
            result[key] = value
        return result

    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=no_duplicate)


def export(outputs, destination):
    require(not destination.exists(), "--out", "请选择一个尚不存在的目录，避免覆盖已有剪辑交付")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".seedance-mini-", dir=destination.parent) as temp:
        staged = Path(temp) / "output"
        staged.mkdir()
        for name, text in outputs.items():
            (staged / name).write_text(text, encoding="utf-8", newline="\n")
        require(not destination.exists(), "--out", "目标目录已被创建")
        staged.rename(destination)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    for command in ("lint", "build"):
        sub = subs.add_parser(command)
        sub.add_argument("project", type=Path)
        sub.add_argument("--assets", type=Path, help="核对本地引用图片文件名")
        sub.add_argument("--strict", action="store_true", help="将语速试读提醒视为错误")
        if command == "build":
            sub.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        project = load_project(args.project)
        warnings = inspect_project(project, args.assets)
        for warning in warnings:
            print(f"提示 · {warning}", file=sys.stderr)
        require(not (args.strict and warnings), "语速检查", "请先解决上述提醒")
        outputs = make_outputs(project)
        if args.command == "build":
            export(outputs, args.out)
            print(f"{len(project['clips'])} 段 · {len(outputs)} 个文件 · {args.out}")
        else:
            print(f"{len(project['clips'])} 段 · 校验通过")
    except (ProjectError, OSError, ValueError) as error:
        print(f"错误 · {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
