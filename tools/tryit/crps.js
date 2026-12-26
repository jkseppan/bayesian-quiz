// CRPS in the browser: a port of crps_normal and crps_lognormal from
// src/bayesian_quiz/scoring.py, for the try-out page's reveal screen.
//
// build.py runs this file under node against the Python functions and refuses
// to build if any case differs by more than 0.05 points. Keep the arithmetic
// in the same order as the Python so the two stay in step.
(function (root) {
    'use strict';

    var SQRT_PI = Math.sqrt(Math.PI);
    var SQRT_2 = Math.sqrt(2);

    // erf for |x| < 2 by the all-positive series
    //   erf(x) = 2/sqrt(pi) * exp(-x^2) * sum_{n>=0} 2^n x^(2n+1) / (1*3*5...(2n+1)),
    // which has no cancellation, so it keeps close to full double precision.
    function erfSeries(x) {
        var x2 = x * x;
        var term = x;
        var sum = x;
        for (var n = 1; n < 200; n++) {
            term *= 2 * x2 / (2 * n + 1);
            sum += term;
            if (term < sum * 1e-17) break;
        }
        return 2 / SQRT_PI * Math.exp(-x2) * sum;
    }

    // erfc for x >= 2 by the continued fraction
    //   erfc(x) = exp(-x^2)/sqrt(pi) * 1/(x + (1/2)/(x + (2/2)/(x + (3/2)/(x + ...)))),
    // evaluated from the tail. It keeps relative precision deep into the tail,
    // where 1 - erf(x) would be all rounding error.
    function erfcFraction(x) {
        var f = x;
        for (var k = 120; k >= 1; k--) f = x + (k / 2) / f;
        return Math.exp(-x * x) / (SQRT_PI * f);
    }

    function erf(x) {
        if (x !== x) return NaN;
        var a = Math.abs(x);
        var value = a < 2 ? erfSeries(a) : 1 - erfcFraction(a);
        return x < 0 ? -value : value;
    }

    function erfc(x) {
        if (x !== x) return NaN;
        var a = Math.abs(x);
        var value = a < 2 ? 1 - erfSeries(a) : erfcFraction(a);
        return x < 0 ? 2 - value : value;
    }

    // CRPS of N(mean, stdev) at trueValue.
    function crpsNormal(mean, stdev, trueValue) {
        var z = (trueValue - mean) / stdev;
        var phi = Math.exp(-z * z / 2) / Math.sqrt(2 * Math.PI);
        var bigPhi = 0.5 * (1 + erf(z / SQRT_2));
        return stdev * (z * (2 * bigPhi - 1) + 2 * phi - 1 / SQRT_PI);
    }

    // CRPS of the lognormal with ln X ~ N(muLog, sigmaLog^2) at trueValue.
    function crpsLognormal(muLog, sigmaLog, trueValue) {
        var mean = Math.exp(muLog + sigmaLog * sigmaLog / 2);
        // Python raises OverflowError here and scores the guess as infinitely bad.
        if (!isFinite(mean)) return Infinity;
        var b = sigmaLog / 2;
        if (trueValue <= 0) return mean * erfc(b) - trueValue;

        var omega = (Math.log(trueValue) - muLog) / sigmaLog;
        var a = (omega - sigmaLog) / SQRT_2;
        var bracket;
        if (a >= 0) bracket = erf(a) + erf(b);
        else if (b > 0.5) bracket = erfc(-a) - erfc(b);
        else bracket = erf(b) - erf(-a);
        return trueValue * erf(omega / SQRT_2) - mean * bracket;
    }

    // CRPS of an estimate as the app stores it: normal (mean, standard
    // deviation) or lognormal (best guess, "times or divide by" factor).
    // Returns null where the Python raises ValueError.
    function crpsEstimate(distribution, mu, sigma, trueValue) {
        if (!isFinite(mu) || !isFinite(sigma) || !isFinite(trueValue)) return null;
        if (distribution === 'lognormal') {
            if (mu <= 0 || sigma <= 1) return null;
            return crpsLognormal(Math.log(mu), Math.log(sigma), trueValue);
        }
        if (sigma <= 0) return null;
        return crpsNormal(mu, sigma, trueValue);
    }

    function crpsToPoints(crps, scale) {
        return 100.0 * Math.exp(-crps / scale);
    }

    var api = {
        erf: erf,
        erfc: erfc,
        crpsNormal: crpsNormal,
        crpsLognormal: crpsLognormal,
        crpsEstimate: crpsEstimate,
        crpsToPoints: crpsToPoints
    };
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    else root.TryItCrps = api;
})(typeof window !== 'undefined' ? window : this);
