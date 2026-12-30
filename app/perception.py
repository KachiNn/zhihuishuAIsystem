"""Evidence scores indicate component candidates. Never use them to authorize actions."""
from dataclasses import dataclass
from app.ui_perception import UI_PERCEPTION

EXTRA_FIELDS = ("tree_group", "repeated_lessons", "lesson_focus", "media_region",
                "overlay_present", "overlay_action", "overlay_blocked")

COMPONENT_PROBE = r"""() => {
    const ui = (__UI__)();
    const overlays = [...document.querySelectorAll(
        'dialog[open],[role=dialog],[role=alertdialog],[aria-modal=true],.ai-notice-wrapper,.el-message-box'
    )].filter(ui.visible);
    const buttons = overlays.flatMap(ui.controls);
    const interactive = buttons.some(ui.hit);
    const result = {
        tree_group:false, repeated_lessons:false, lesson_focus:false,
        media_region:[...document.querySelectorAll('video')].some(node => ui.visible(node) &&
            (node.controls || node.closest('[role=region],figure,[aria-label*=播放]') ||
             node.parentElement?.querySelector('[aria-label*=播放]'))),
        overlay_present:overlays.length>0, overlay_action:interactive,
        overlay_blocked:buttons.length>0 && !interactive,
    };
    const groups = document.querySelectorAll('[role=tree],nav,aside,ol,ul,[role=list],[aria-label*=目录],[aria-label*=章节]');
    for (const group of [...groups].slice(0,100)) {
        if (!ui.rendered(group) || group.closest('.ai-test-question-wrapper,[role=dialog]')) continue;
        const caption = group.getAttribute('aria-label') || group.querySelector('h1,h2,h3,[role=heading]')?.innerText || '';
        const rows = 'li,[role=treeitem],[role=listitem]';
        const items = [...group.querySelectorAll(rows)].slice(0,120)
            .filter(node => !node.querySelector(rows) && ui.rendered(node));
        const count = items.filter(node => /课时|视频|第.{1,4}[章节讲]|\d{1,2}:\d{2}/.test(ui.name(node))
            || node.querySelector('[role=progressbar],progress,[aria-label*=视频]')).length;
        const named = /课程目录|课时|章节|学习目录|课程大纲/.test(caption);
        if (count < 2 && !(named && items.length >= 2)) continue;
        result.tree_group = named || group.matches('[role=tree]');
        result.repeated_lessons = true;
        result.lesson_focus = items.some(node => node.matches('[aria-selected=true],[aria-current=step],[aria-current=true],.current'));
        if (result.tree_group) break;
    }
    return result;
}""".replace("__UI__", UI_PERCEPTION)


COMPONENTS = {
    "catalog": (6, dict(catalog=4, lessons=4, tree_group=2, repeated_lessons=4, lesson_focus=2)),
    "player": (6, dict(video=4, player=3, media_region=2)),
    "sheet": (5, dict(questions=3, answer_controls=3, task_submit=2, task_feedback=2)),
    "assignment": (5, dict(homework=1, homework_context=3, task_rows=2, homework_list=5)),
    "mastery": (6, dict(mastery=1, mastery_context=3, mastery_cards=4, mastery_progress=3)),
    "overlay": (4, dict(overlay_present=2, overlay_action=2, overlay_blocked=2, embedded_quiz=4)),
}


@dataclass(frozen=True)
class PageSnapshot:
    route: str
    signals: frozenset[str]

    @classmethod
    def from_probe(cls, route, raw, fields):
        return cls(route, frozenset(key for key in fields if raw.get(key) is True))

    def components(self):
        results = []
        for name, (threshold, weights) in COMPONENTS.items():
            evidence = [key for key in weights if key in self.signals]
            if evidence:
                results.append(dict(name=name, evidence=evidence, threshold=threshold,
                                    score=sum(weights[key] for key in evidence)))
        return results
