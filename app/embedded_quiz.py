"""Selectors for the in-player question component, shared by read-only and course probes."""

from app.ui_perception import UI_PERCEPTION

FIND_EMBEDDED = r"""() => {
    if (location.protocol !== 'https:' || !location.hostname.endsWith('.zhihuishu.com')
        || location.pathname.replace(/\/$/, '') !== '/study/index'
        || !new URLSearchParams(location.search).get('recruitAndCourseId')) return [];
    return [...document.querySelectorAll('.ai-test-question-wrapper .question-body')].filter(body => {
        const box = body.getBoundingClientRect();
        if (!box.width || !box.height || box.bottom <= 0 || box.right <= 0
                || box.left >= innerWidth || box.top >= innerHeight) return false;
        for (let el = body; el; el = el.parentElement) {
            const s = getComputedStyle(el);
            if (el.hidden || el.inert || el.getAttribute('aria-hidden') === 'true'
                || s.visibility !== 'visible' || s.display === 'none' || Number(s.opacity) === 0) return false;
        }
        return !!body.querySelector('.ques-card-box .row .question');
    });
}"""


# Only observe state here. Both diagnostics and playback use the same decision,
# so transient UI never changes the course's layout identity.
OBSERVE_QUIZ = r"""() => {
    const bodies = (__BODIES__)();
    const result = (phase, control=null) => ({phase, control, bodies});
    if (location.protocol !== 'https:' || !location.hostname.endsWith('.zhihuishu.com')
        || location.pathname.replace(/\/$/, '') !== '/study/index'
        || !new URLSearchParams(location.search).get('recruitAndCourseId')) return result('none');
    const ui = (__UI__)();
    const {visible} = ui;
    const start = /^(?:(?:好的|确定),?)?(?:继续|去|开始|立即|进入)(?:答题|作答|练习)$/;
    const accept = /^(好的?|确定|确认|我知道了|知道了|明白了)[!。]?$/;
    const resume = /^(继续学习|继续播放|返回视频|继续观看)$/;
    const roots = ui.layers(
        '.ai-test-question-wrapper,.ai-notice-wrapper,.el-message-box,[role=dialog],.el-dialog,' +
        '[class*=popup i],[class*=remind i],[class*=modal i],[class*=quiz i],[class*=ai-test i],[class*=alert i]',
        name => start.test(name) || accept.test(name) || resume.test(name));
    const notices = new Set(), returns = new Set();
    for (const root of roots) {
        const caption = ui.name(root);
        const prompt = /随堂|课堂练习|课堂小测|视频答题|继续答题|答题提醒|继续作答|弹题|请.{0,6}答题|完成.{0,6}答题/.test(caption);
        const player = root.matches('.ai-test-question-wrapper,[class*=ai-test i]');
        const notice = root.matches('.ai-notice-wrapper,[class*=remind i],.el-message-box');
        const excluded = /考试|交卷|提交试卷|作业|验证码|安全验证|人机验证|退出|删除|支付/.test(caption);
        const hasCard = !!root.querySelector('.ques-card-box .option');
        for (const el of ui.controls(root)) {
            if (el.closest('.option,.options,.ques-card-box')) continue;
            const name = ui.name(el);
            if (resume.test(name) && (player || (prompt && /已提交|答题完成|回答正确|回答错误|作答结果/.test(caption)))) {
                returns.add(el);
                continue;
            }
            if (excluded || (!accept.test(name) && !start.test(name))) continue;
            if (hasCard && (!el.closest('.ai-notice-wrapper-right') || el.closest('.question-body'))) continue;
            const direct = start.test(name);
            const score = (prompt ? 4 : 0) + (direct ? 4 : 1) + (notice ? 2 : 0)
                + (player || bodies.length || document.querySelector('video') ? 1 : 0)
                + (root.matches('dialog,[role=dialog],[role=alertdialog],[aria-modal=true]') ? 1 : 0);
            if ((prompt || direct) && score >= 6) notices.add(el);
        }
    }
    const panels = [...document.querySelectorAll('.ai-test-question-wrapper')].filter(visible);
    if (panels.length > 1) return result('ambiguous');
    const scope = panels[0];
    if (scope && bodies.length <= 1 && !returns.size) {
        const finished = [...scope.querySelectorAll('.submit-footer .done,.submit-footer .submit-btn,' +
            '.analyze .correct-ops,.analyze.ques-card-box,.result-title,.review-title')]
            .some(el => visible(el) && (el.matches('.correct-ops,.analyze.ques-card-box')
                || /^(已提交|已完成|答题结果|作答结果|答题完成)$/.test(el.innerText.trim())));
        if (finished) {
            const targets = new Set();
            for (const node of scope.querySelectorAll(
                '[aria-label],[title],[class*="close" i],[class*="guanbi" i],button,[role=button],i,span,svg,use,img'
            )) {
                if (node.closest('.option,.options,.ques-card-box,.analyze,.submit-footer,[disabled],'
                    + '[aria-disabled=true],.disabled,.is-disabled')) continue;
                const label = node.getAttribute('aria-label') || node.getAttribute('title') || node.getAttribute('alt') || '';
                const icon = [node.getAttribute('class'),node.getAttribute('href'),node.getAttribute('xlink:href')]
                    .join(' ');
                const header = node.closest('.header-box,header,.question-header,.quiz-header,.el-dialog__header');
                const cross = /^[×✕✖⨯]$/.test(node.textContent.trim());
                if (!/^(关闭|关闭弹窗|关闭解析|close)$/i.test(label)
                    && !/(?:^|[\s_#-])(?:close|guanbi)(?:$|[\s_\d-]|Btn|Icon)/i.test(icon)
                    && !(cross && (header || node.matches('button,[role=button]')))) continue;
                const target = node.closest('button,[role=button],a,svg') || node;
                if (scope.contains(target) && visible(target) && visible(node)) targets.add(target);
            }
            for (const node of targets)
                if (![...targets].some(other => other !== node && other.contains(node))) returns.add(node);
            if (!returns.size) return result('submitted');
        } else if (!bodies.length && !notices.size) return result('loading');
    }
    if (bodies.length > 1) return result('ambiguous');
    if (notices.size || returns.size) {
        const reachable = [...notices, ...returns].filter(ui.hit);
        if (!reachable.length) return result('blocked');
        if (reachable.length > 1) return result('ambiguous');
        return result(notices.has(reachable[0]) ? 'reminder' : 'review', reachable[0]);
    }
    if (!bodies.length) return result('none');
    const rows = bodies[0].querySelectorAll('.ques-card-box .options > .option');
    if (rows.length < 2) return result('loading');
    const onscreen = [...rows].filter(visible);
    if (onscreen.length && !onscreen.some(ui.hit)) return result('blocked');
    return result('question');
}""".replace("__BODIES__", FIND_EMBEDDED).replace("__UI__", UI_PERCEPTION)


# Compare like-for-like parts of peer rows. For example the common class
# "class-question-select" is not a selection signal, but an added modifier is.
CHOICE_STATE = r"""row => {
    const peers = [...row.parentElement.children].filter(el=>el!==row && el.matches('.option'));
    const parts = el => [el, el.querySelector('.class-question-select'), el.querySelector('.answer'),
        el.querySelector('[role=radio],[role=checkbox],input[type=checkbox],input[type=radio]')];
    const nodes = parts(row);
    const others = peers.map(parts);
    const flags = ['aria-checked','aria-selected','aria-pressed','data-selected','data-checked'];
    for (const n of nodes.filter(Boolean)) {
        if (n.matches('input[type=radio],input[type=checkbox]')) return {on:n.checked, source:'native'};
        for (const key of flags) {
            const value = n.getAttribute(key);
            if (['true','false','1','0'].includes(value))
                return {on:value==='true'||value==='1',source:'attribute'};
        }
        const state = n.getAttribute('data-state');
        if (['checked','unchecked','selected','unselected','on','off'].includes(state))
            return {on:['checked','selected','on'].includes(state),source:'state'};
    }
    const paint = [];
    for (const [i,n] of nodes.entries()) {
        if (!n) continue;
        for (const k of n.classList) {
            const token = k.replace(/([a-z])([A-Z])/g,'$1-$2').toLowerCase();
            if (/(^|[-_])(no|not|un|default|hover|focus|disabled|normal|inactive|unchecked|unselected)([-_]|$)/.test(token)) continue;
            // A multi-select can legitimately have every option checked.
            if (/^(active|selected|checked|cur|chosen|is-active|is-checked|is-selected|is-select|option-selected)$/.test(token))
                return {on:true,source:'modifier'};
            if (others.length && others.every(p=>p[i]?.classList.contains(k))) continue;
            if (/(^|[-_])(active|activated|checked|selected|chosen|choose|picked|cur|current|on|isselect|isselected)([-_]|$)/.test(token)
                || token === 'select' || (i===0 && /[-_]select$/.test(token)))
                return {on:true,source:'modifier'};
        }
        if (i<2) paint.push([n.style.backgroundColor,n.style.borderColor,n.style.color,n.style.fill].join('|'));
    }
    return {on:false,source:'none',paint:paint.join(';')};
}"""
