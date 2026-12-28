// Scoring in the browser: a port of crps_normal, crps_estimate, crps_scale and
// points_estimate from src/bayesian_quiz/scoring.py, for the try-out page's
// reveal screen.
//
// A normal question is scored in its own units. A log-normal question is
// scored on the logarithm: the CRPS of N(ln guess, ln factor) at ln answer,
// and its Scale is a "times or divide by" factor, so the divisor is ln(Scale).
//
// build.py runs this file under node against the Python functions and refuses
// to build if any case differs by more than 0.05 points. Keep the arithmetic
// in the same order as the Python so the two stay in step.
(function (root) {
    'use strict';

    var SQRT_PI = Math.sqrt(Math.PI);
    var SQRT_2 = Math.sqrt(2);

    // erf by the all-positive series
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

    function erf(x) {
        if (x !== x) return NaN;
        var a = Math.abs(x);
        var value = a < 6 ? erfSeries(a) : 1;   // beyond 6 it is 1 to the last bit
        return x < 0 ? -value : value;
    }

    // CRPS of N(mean, stdev) at trueValue.
    function crpsNormal(mean, stdev, trueValue) {
        var z = (trueValue - mean) / stdev;
        var phi = Math.exp(-z * z / 2) / Math.sqrt(2 * Math.PI);
        var bigPhi = 0.5 * (1 + erf(z / SQRT_2));
        return stdev * (z * (2 * bigPhi - 1) + 2 * phi - 1 / SQRT_PI);
    }

    // crps_estimate: the CRPS of an estimate as the app stores it.
    //   normal: mu is the mean and sigma the standard deviation; the result is
    //   in the question's own units.
    //   lognormal: mu is the best guess (the median) and sigma the "times or
    //   divide by" factor; the result is the CRPS of ln X at ln trueValue, so
    //   ten times too high and ten times too low are equally wrong.
    // Returns null where the Python raises ValueError.
    function crpsEstimate(distribution, mu, sigma, trueValue) {
        if (!isFinite(mu) || !isFinite(sigma) || !isFinite(trueValue)) return null;
        if (distribution === 'lognormal') {
            if (mu <= 0 || trueValue <= 0 || sigma <= 1) return null;
            return crpsNormal(Math.log(mu), Math.log(sigma), Math.log(trueValue));
        }
        if (sigma <= 0) return null;
        return crpsNormal(mu, sigma, trueValue);
    }

    function crpsToPoints(crps, scale) {
        return 100.0 * Math.exp(-crps / scale);
    }

    // crps_scale: the CRPS that costs a factor e of the points. null for a
    // log-normal Scale that is not a factor above 1.
    function crpsScale(distribution, scale) {
        if (distribution !== 'lognormal') return scale;
        if (!(scale > 1)) return null;
        return Math.log(scale);
    }

    // points_estimate: the one rule for scoring. null where the Python raises.
    function pointsEstimate(distribution, mu, sigma, trueValue, scale) {
        var crps = crpsEstimate(distribution, mu, sigma, trueValue);
        var divisor = crpsScale(distribution, scale);
        if (crps === null || divisor === null) return null;
        return crpsToPoints(crps, divisor);
    }

    var api = {
        erf: erf,
        crpsNormal: crpsNormal,
        crpsEstimate: crpsEstimate,
        crpsToPoints: crpsToPoints,
        crpsScale: crpsScale,
        pointsEstimate: pointsEstimate
    };
    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    else root.TryItCrps = api;
})(typeof window !== 'undefined' ? window : this);
