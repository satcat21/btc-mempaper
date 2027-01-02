/**
 * Show/hide toggle for password fields.
 *
 * A hidden field is only useful while nobody is checking it. Entering a Wi-Fi
 * key or a new admin password from a phone, with no way to read back what was
 * typed, turns a typo into a failed connection or a lockout that is discovered
 * later and traced with difficulty. Every password input on the page gets a
 * control to reveal its own contents.
 *
 * Applied by observation rather than by calling a function at each input, for
 * two reasons: the settings page builds most of its fields in JavaScript, some
 * of them inside modals that do not exist until they are opened, and a list of
 * call sites is a list to keep in step with every new field. Watching for the
 * inputs themselves cannot fall behind.
 *
 * Styles travel with the component so a page needs only the one script tag.
 * The mask-image treatment matches .themed-mask-icon in config.css: the SVG
 * colours itself from currentColor, so it stays legible on either theme and on
 * the hotspot page, which defines no theme variables at all.
 */
(function () {
    'use strict';

    const SHOWN = '/static/icons/visibility.svg';
    const HIDDEN = '/static/icons/visibility_off.svg';
    const STYLE_ID = 'mempaper-password-toggle-style';

    const injectStyles = () => {
        if (document.getElementById(STYLE_ID)) return;
        const css = [
            '.pw-toggle-wrap{position:relative;display:block;width:100%}',
            '.pw-toggle-wrap>input{width:100%;box-sizing:border-box;padding-right:2.4em}',
            '.pw-toggle-btn{position:absolute;top:50%;right:.55em;transform:translateY(-50%);',
            'display:flex;align-items:center;justify-content:center;width:1.9em;height:1.9em;',
            'padding:0;border:0;background:transparent;cursor:pointer;opacity:.65;',
            'border-radius:4px;transition:opacity .12s ease}',
            '.pw-toggle-btn:hover,.pw-toggle-btn:focus-visible{opacity:1}',
            '.pw-toggle-btn:focus-visible{outline:2px solid currentColor;outline-offset:1px}',
            '.pw-toggle-btn>span{display:block;width:1.15em;height:1.15em;',
            'background-color:currentColor;-webkit-mask-repeat:no-repeat;mask-repeat:no-repeat;',
            '-webkit-mask-size:contain;mask-size:contain;',
            '-webkit-mask-position:center;mask-position:center}',
            '@media (prefers-reduced-motion:reduce){.pw-toggle-btn{transition:none}}'
        ].join('');
        const el = document.createElement('style');
        el.id = STYLE_ID;
        el.textContent = css;
        (document.head || document.documentElement).appendChild(el);
    };

    const label = (revealed) => {
        const t = window.translations || {};
        return revealed
            ? (t.hide_password || 'Hide password')
            : (t.show_password || 'Show password');
    };

    const paint = (icon, btn, revealed) => {
        const path = revealed ? HIDDEN : SHOWN;
        icon.style.webkitMaskImage = "url('" + path + "')";
        icon.style.maskImage = "url('" + path + "')";
        btn.title = label(revealed);
        btn.setAttribute('aria-label', btn.title);
        btn.setAttribute('aria-pressed', revealed ? 'true' : 'false');
    };

    const decorate = (input) => {
        if (!input || input.dataset.pwToggle === '1') return;
        if (input.type !== 'password') return;
        // A field nobody can reach needs no control, and wrapping one that is
        // display:none would measure zero and place the button at random.
        if (input.getAttribute('aria-hidden') === 'true') return;
        input.dataset.pwToggle = '1';

        const parent = input.parentNode;
        if (!parent) return;

        const wrap = document.createElement('div');
        wrap.className = 'pw-toggle-wrap';
        // The button is centred on the wrapper, so the wrapper must be exactly
        // as tall as the field: the field's outer spacing goes on the wrapper.
        const { marginTop, marginBottom } = getComputedStyle(input);
        wrap.style.marginTop = marginTop;
        wrap.style.marginBottom = marginBottom;
        input.style.marginTop = input.style.marginBottom = '0';
        parent.insertBefore(wrap, input);
        wrap.appendChild(input);

        const btn = document.createElement('button');
        // Explicitly a button: these inputs sit inside <form> elements, where
        // the default type is submit and a click would post the form instead
        // of revealing anything.
        btn.type = 'button';
        btn.className = 'pw-toggle-btn';
        btn.tabIndex = 0;

        const icon = document.createElement('span');
        btn.appendChild(icon);
        paint(icon, btn, false);

        btn.addEventListener('click', function (e) {
            e.preventDefault();
            e.stopPropagation();
            const revealed = input.type === 'text';
            input.type = revealed ? 'password' : 'text';
            paint(icon, btn, !revealed);
            // The caret goes back where it was: switching type moves it to the
            // end, which is wrong for someone correcting a character mid-string.
            try {
                const pos = input.value.length;
                input.focus({ preventScroll: true });
                input.setSelectionRange(pos, pos);
            } catch { /* setSelectionRange is not valid on every type */ }
        });

        wrap.appendChild(btn);
    };

    const scan = (root) => {
        if (!root || !root.querySelectorAll) return;
        const found = root.querySelectorAll('input[type="password"]');
        for (let i = 0; i < found.length; i++) decorate(found[i]);
    };

    const start = () => {
        injectStyles();
        scan(document);
        if (!window.MutationObserver) return;
        new MutationObserver(function (records) {
            for (let i = 0; i < records.length; i++) {
                const rec = records[i];
                // A field that becomes a password field after it is already on
                // the page is not an insertion, so watching children alone
                // would let it through undecorated. decorate() is idempotent,
                // and the toggle's own type flipping lands here harmlessly.
                if (rec.type === 'attributes') {
                    decorate(rec.target);
                    continue;
                }
                const added = rec.addedNodes;
                for (let j = 0; j < added.length; j++) {
                    const node = added[j];
                    if (node.nodeType !== 1) continue;
                    if (node.tagName === 'INPUT') decorate(node);
                    else scan(node);
                }
            }
        }).observe(document.documentElement, {
            childList: true,
            subtree: true,
            attributes: true,
            attributeFilter: ['type']
        });
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', start);
    } else {
        start();
    }
})();
