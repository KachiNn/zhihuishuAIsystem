"""Read-only DOM primitives shared by diagnostics and browser actions."""

UI_PERCEPTION = r"""() => {
    const name = node => (node.innerText || node.getAttribute('aria-label') ||
        node.value || node.getAttribute('title') || '').normalize('NFKC').replace(/\s+/g, '');
    const rendered = node => {
        if (!node?.isConnected) return false;
        const box = node.getBoundingClientRect();
        if (!box.width || !box.height) return false;
        for (let parent = node; parent; parent = parent.parentElement) {
            const style = getComputedStyle(parent);
            if (parent.hidden || parent.inert || parent.getAttribute('aria-hidden') === 'true'
                || style.visibility !== 'visible' || style.display === 'none' || +style.opacity === 0) return false;
        }
        return true;
    };
    const visible = node => {
        if (!rendered(node)) return false;
        const box = node.getBoundingClientRect();
        return box.bottom > 0 && box.right > 0 && box.top < innerHeight && box.left < innerWidth;
    };
    const disabled = node => !!node.closest(':disabled,[disabled],.disabled,.is-disabled,[aria-disabled=true],[inert]');
    const hit = node => {
        if (!visible(node) || disabled(node)) return null;
        const box = node.getBoundingClientRect();
        const left = Math.max(0, box.left), top = Math.max(0, box.top);
        const width = Math.min(innerWidth, box.right) - left;
        const height = Math.min(innerHeight, box.bottom) - top;
        for (const [horizontal, vertical] of [[.5,.5],[.25,.5],[.75,.5],[.5,.25],[.5,.75]]) {
            const x = left + horizontal * width, y = top + vertical * height;
            const front = document.elementFromPoint(x, y);
            if (!front || !node.contains(front) || disabled(front)) continue;
            const child = front.closest('button,a,input,[role=button]');
            if (child && child !== node && node.contains(child)) continue;
            return {x:x-box.left-(node.clientLeft || 0), y:y-box.top-(node.clientTop || 0)};
        }
        return null;
    };
    const interactive = 'button,a,[role=button],input[type=button],[onclick],[tabindex="0"],' +
        '.el-button,[class*=btn i],.submits,[class*=confirm i]';
    const controls = root => {
        const nodes = [...root.querySelectorAll(interactive)].filter(visible);
        return nodes.filter(node => !nodes.some(other => other !== node &&
            node.contains(other) && name(node) === name(other) && getComputedStyle(other).pointerEvents !== 'none'));
    };
    const layers = (known, relevant) => {
        const roots = new Set(document.querySelectorAll(known + ',dialog,[role=alertdialog],[aria-modal=true]'));
        for (const button of document.querySelectorAll(interactive)) {
            if (!relevant(name(button)) || !visible(button)) continue;
            let parent = button.parentElement;
            for (let depth = 0; parent && parent !== document.body && depth < 6; depth++, parent = parent.parentElement) {
                if (roots.has(parent)) break;
                if (['fixed','absolute'].includes(getComputedStyle(parent).position) &&
                    name(parent).length > name(button).length) {
                    roots.add(parent);
                    break;
                }
            }
        }
        return [...roots].filter(visible);
    };
    return {name, rendered, visible, disabled, hit, controls, layers};
}"""

HIT_POINT = "node => (" + UI_PERCEPTION + ")().hit(node)"
