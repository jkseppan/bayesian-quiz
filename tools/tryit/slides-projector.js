// Runs inside slides-projector.html, the projector's page as the try-out shows it.
// The page holds one <template> per intro slide, each the fragment the app's own
// projector template rendered. This puts one of them in #main-content, where the
// app's page puts it. The try-out page says which: by the address's #name when
// the frame loads, and by a message afterwards.
(function () {
    'use strict';

    var main = document.getElementById('main-content');
    var names = Array.prototype.map.call(
        document.querySelectorAll('template[id^="slide-"]'),
        function (t) { return t.id.slice('slide-'.length); }
    );

    function show(name) {
        var source = document.getElementById('slide-' + name);
        if (!source || names.indexOf(name) < 0) return false;
        main.replaceChildren(source.content.cloneNode(true));
        document.documentElement.setAttribute('data-slide', name);
        return true;
    }

    window.addEventListener('message', function (event) {
        var data = event.data;
        if (data && typeof data.tryitSlide === 'string') show(data.tryitSlide);
    });
    window.addEventListener('hashchange', function () { show(location.hash.slice(1)); });

    if (!show(location.hash.slice(1))) show(names[0]);
    if (window.parent !== window) window.parent.postMessage({tryitSlidesReady: true}, '*');
})();
