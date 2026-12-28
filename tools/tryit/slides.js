// The intro slides on the try-out page: Previous / Next, the arrow keys, the
// projector slide scaled to the page, and "See it large".
//
// The projector slide is the app's projector page in a frame of its own
// (slides-projector.html), always 1280 by 720 so that its vmin sizes come out
// as on a projector; this script only scales that frame to the width it has
// and tells it which slide to show. The phone slide is the app's participant
// fragment for the same slide, put where the app's page puts it.
(function () {
    'use strict';

    var DESIGN_WIDTH = 1280;
    var PROJECTOR_WAIT_MS = 8000;
    var slides = JSON.parse(document.getElementById('tryit-slides').textContent);
    var section = document.getElementById('slides');
    var frame = document.getElementById('stage-frame');
    var stage = document.getElementById('stage');
    var scroller = document.getElementById('stage-scroll');
    var projector = document.getElementById('slide-projector');
    var phone = document.getElementById('slides-phone-main');
    var prev = document.getElementById('slide-prev');
    var next = document.getElementById('slide-next');
    var large = document.getElementById('slide-large');
    var count = document.getElementById('slide-count');
    var title = document.getElementById('slide-title');
    var navCount = document.getElementById('nav-count');
    var dots = document.getElementById('nav-dots');
    var index = 0;

    slides.forEach(function () { dots.appendChild(document.createElement('i')); });

    function tellProjector() {
        // The frame may be a different origin from this page (a sandboxed viewer), so the
        // slide's name goes by message. It is not private: any listener may have it.
        try { projector.contentWindow.postMessage({tryitSlide: slides[index].name}, '*'); } catch (e) { /* not loaded yet */ }
    }

    function show(to) {
        index = Math.max(0, Math.min(slides.length - 1, to));
        var slide = slides[index];
        var source = document.getElementById('frag-intro-' + slide.name);
        phone.replaceChildren(source.content.cloneNode(true));
        count.textContent = 'Slide ' + (index + 1) + ' of ' + slides.length;
        title.textContent = slide.title;
        navCount.textContent = (index + 1) + ' / ' + slides.length;
        Array.prototype.forEach.call(dots.children, function (dot, i) {
            dot.setAttribute('data-on', i === index ? 'true' : 'false');
        });
        prev.disabled = index === 0;
        next.disabled = index === slides.length - 1;
        section.setAttribute('data-slide', slide.name);
        tellProjector();
    }

    function fit() {
        projector.style.transform = 'scale(' + (stage.clientWidth / DESIGN_WIDTH) + ')';
    }

    // "See it large": the slide at 960 px wide or the width of the window, whichever is
    // more. On a phone that is wider than the screen, so the frame scrolls sideways.
    function layoutLarge() {
        var on = frame.getAttribute('data-large') === 'true';
        frame.style.width = '';
        frame.style.marginLeft = '';
        frame.style.marginRight = '';
        if (on) {
            var viewport = document.documentElement.clientWidth;
            var column = section.getBoundingClientRect();
            if (viewport > 520 && viewport - 32 > column.width) {
                var width = Math.min(viewport - 32, DESIGN_WIDTH + 6);
                frame.style.width = width + 'px';
                frame.style.marginLeft = ((viewport - width) / 2 - column.left) + 'px';
                frame.style.marginRight = '0';
            }
        }
        fit();
    }

    function setLarge(on) {
        frame.setAttribute('data-large', on ? 'true' : 'false');
        large.setAttribute('aria-pressed', on ? 'true' : 'false');
        large.textContent = on ? 'Back to small' : 'See it large';
        if (!on) scroller.scrollLeft = 0;
        layoutLarge();
    }

    prev.addEventListener('click', function () { show(index - 1); });
    next.addEventListener('click', function () { show(index + 1); });
    large.addEventListener('click', function () { setLarge(frame.getAttribute('data-large') !== 'true'); });
    stage.addEventListener('click', function () { setLarge(frame.getAttribute('data-large') !== 'true'); });

    // Left and right arrows step the slides while this section is on screen, unless the
    // keys are needed where the focus is: a field, a choice, or the sideways scroll.
    document.addEventListener('keydown', function (event) {
        if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
        if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.defaultPrevented) return;
        var target = event.target;
        if (target && target.closest && target.closest('input, textarea, select, [contenteditable]')) return;
        var box = section.getBoundingClientRect();
        var onScreen = box.bottom > 0 && box.top < window.innerHeight;
        if (!onScreen && !section.contains(target)) return;
        event.preventDefault();
        show(index + (event.key === 'ArrowRight' ? 1 : -1));
    });

    // The projector's frame says when it is up. If it never does (a viewer that will not
    // load a frame), say so rather than leave a blank slide; the phone slide still works.
    var hint = document.getElementById('slide-hint');
    var hintText = hint.textContent;
    var projectorUp = false;
    window.addEventListener('message', function (event) {
        if (event.source !== projector.contentWindow || !event.data || !event.data.tryitSlidesReady) return;
        projectorUp = true;
        hint.textContent = hintText;
        frame.removeAttribute('data-missing');
        tellProjector();
    });
    setTimeout(function () {
        if (projectorUp) return;
        frame.setAttribute('data-missing', 'true');
        hint.textContent = 'The projector slide has not loaded in this view. The phone slide below still steps through the same four slides.';
    }, PROJECTOR_WAIT_MS);
    projector.addEventListener('load', tellProjector);

    if (window.ResizeObserver) new ResizeObserver(fit).observe(stage);
    window.addEventListener('resize', layoutLarge);

    // A link to this section from further down the page.
    Array.prototype.forEach.call(document.querySelectorAll('a[href="#slides"]'), function (link) {
        link.addEventListener('click', function (event) {
            event.preventDefault();
            section.scrollIntoView({block: 'start'});
        });
    });

    show(0);
    fit();

    window.TryItSlides = {
        show: show,
        state: function () { return {index: index, name: slides[index].name, count: slides.length}; }
    };
})();
