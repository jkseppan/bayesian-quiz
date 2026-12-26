// Used by build.py only. Reads {"calls": [[name, arg, ...], ...]} on stdin,
// runs each call against crps.js and app-port.js, and prints the results as
// JSON, so the Python side can compare them with the real app.
'use strict';

const crps = require('./crps.js');
const port = require('./app-port.js');
const fns = Object.assign({}, crps, port);

// JSON has no NaN or Infinity: carry them as words.
function encode(value) {
    if (typeof value === 'number' && !isFinite(value)) return value !== value ? 'nan' : value > 0 ? 'inf' : '-inf';
    if (Array.isArray(value)) return value.map(encode);
    if (value && typeof value === 'object') {
        const out = {};
        for (const key of Object.keys(value)) out[key] = encode(value[key]);
        return out;
    }
    return value;
}

let input = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (chunk) => { input += chunk; });
process.stdin.on('end', () => {
    const calls = JSON.parse(input).calls;
    const results = calls.map((call) => {
        const fn = fns[call[0]];
        if (typeof fn !== 'function') throw new Error('no such function: ' + call[0]);
        return encode(fn.apply(null, call.slice(1)));
    });
    process.stdout.write(JSON.stringify(results));
});
