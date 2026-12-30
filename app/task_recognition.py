"""Read-only evidence for assignment and mastery views. Never export page text."""

TASK_FIELDS = (
    "homework_context", "mastery", "mastery_context",
    "mastery_cards", "mastery_progress", "task_rows", "answer_controls",
    "task_submit", "task_feedback", "task_conflict",
)

TASK_PROBE = r"""() => {
    const shown = node => {
        if (!node.getClientRects().length || node.closest('[hidden],[inert],[aria-hidden=true]')) return false;
        for (let parent=node; parent; parent=parent.parentElement) {
            const style = getComputedStyle(parent);
            if (style.visibility !== 'visible' || +style.opacity === 0) return false;
        }
        return true;
    };
    const text = node => (node.innerText || node.getAttribute('aria-label') || node.value || '')
        .normalize('NFKC').replace(/\s+/g,'');
    const all = (selector, root=document) => [...root.querySelectorAll(selector)].filter(shown);
    const content = node => !node.closest('nav,aside,[role=navigation],.ai-test-question-wrapper,.ai-notice-wrapper');
    const action = 'button,a,[role=button],[role=tab],[role=menuitem],input[type=submit],.el-button,[class*=btn i]';
    const entries = all(action + ',nav li,[class*=menu i] li,.el-tabs__item').map(text).filter(name => name.length <= 25);
    const labels = all('h1,h2,h3,[role=heading],[class*=title i],.breadcrumb,[aria-current=page],[role=tab][aria-selected=true]')
        .filter(node => content(node) || node.matches('[aria-current=page],[aria-selected=true]'))
        .filter(node => !node.closest('.question-item,.questionContent,[class*=option i]'))
        .map(text).filter(name => name.length <= 48);
    const actions = all(action).filter(content).map(text).filter(name => name.length <= 18);
    const assignment = /作业|课后练习|课后任务/;
    const mastery = /掌握度|熟练度|知识点练习|知识点自测/;
    const taskSubmit = actions.some(name => /^(确认)?提交(作业|答案|作答|练习)?$/.test(name));
    const homeworkContext = labels.some(name => assignment.test(name)) ||
        actions.some(name => /^(确认)?提交作业$/.test(name));
    const masteryCards = all('.mastery-content .chunk-list .item-box,.mastery-content .item-box-name').some(content);
    const masteryContext = masteryCards || labels.some(name => mastery.test(name)) ||
        all('.mastery-name,[class*=mastery i] [role=progressbar]').some(content);
    const scope = all('main,[role=main],.mastery-content,[class*=homework i],[class*=assignment i]').filter(content);
    const rowCandidates = all('tr,[role=row],li,article,[class*=item i],[class*=card i]').filter(content);
    const taskRows = rowCandidates.some(row => {
        const value = text(row);
        return value.length <= 300 && /截止|提交时间|待提交|未提交|已提交|已批阅|已批改|已逾期/.test(value)
            && (/去完成|去提交|开始作答|查看详情|查看作业|继续作答/.test(value)
                || (row.matches('tr,[role=row]') && row.querySelectorAll('td,[role=cell]').length >= 2));
    });
    const taskTable = all('table,[role=table]').some(node => content(node) &&
        /作业名称|作业标题/.test(text(node)) && /截止|提交状态/.test(text(node)) &&
        !!all('td,[role=cell]', node).length);
    const homeworkList = taskTable || taskRows && (homeworkContext || scope.some(node =>
        node.matches('[class*=homework i],[class*=assignment i]') || /作业名称|作业列表/.test(text(node))));
    const progress = [...scope, ...rowCandidates].some(node =>
        /(?:掌握度|熟练度)[:：]?\d{1,3}(\.\d+)?%/.test(text(node)) ||
        (masteryContext && !!all('[role=progressbar],progress', node).length));
    const questions = all('.questionContent,[class*=question-item i],[class*=questionItem],.ques-card-box,fieldset,[role=radiogroup],[class*=question-card i]')
        .filter(content).filter(node => !node.matches('fieldset,[role=radiogroup]') || homeworkContext || masteryContext);
    const answerControls = questions.some(node =>
        all('input[type=radio],input[type=checkbox],[role=radio],[role=checkbox],.option,.el-radio,.el-checkbox',node).length >= 2 ||
        all('textarea,input[type=text],[contenteditable=true]',node).length > 0);
    const feedback = questions.some(node => /正确答案|参考答案|答案解析|标准答案/.test(text(node))) ||
        labels.some(name => /作业结果|答题结果|作答记录与解析|练习结果/.test(name));
    return {
        homework: entries.some(name => assignment.test(name)), homework_list: homeworkList,
        homework_context: homeworkContext, mastery: entries.some(name => mastery.test(name)),
        mastery_context: masteryContext, mastery_cards: masteryCards, mastery_progress: progress,
        task_rows: taskRows, questions: questions.length > 0, answer_controls: answerControls,
        task_submit: taskSubmit, task_feedback: feedback, task_conflict: homeworkContext && masteryContext,
    };
}"""


def task_kind(features):
    homework = features["homework_context"]
    mastery = features["mastery_context"]
    if features["task_conflict"] or ((homework or features["homework_list"]) and mastery):
        return "task_ambiguous"
    if features["questions"]:
        if homework or mastery:
            if features["task_feedback"] and not features["task_submit"]:
                return "task_review_candidate"
            if features["answer_controls"] or features["task_submit"]:
                return "homework_detail_candidate" if homework else "mastery_practice_candidate"
        return "question_candidate"
    if features["homework_list"]:
        return "homework_list_candidate"
    if mastery and (features["mastery_cards"] or features["mastery_progress"]):
        return "mastery_overview_candidate"
    return None
