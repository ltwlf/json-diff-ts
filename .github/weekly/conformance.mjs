import { readFileSync } from 'node:fs';
import { isDeepStrictEqual as equal } from 'node:util';
import { applyAtom, revertAtom, validateAtom } from '../../dist/index.js';

function matches({ delta, source, target, level }) {
  try {
    return validateAtom(delta).valid &&
      equal(applyAtom(structuredClone(source), delta), target) &&
      (level !== 2 || equal(revertAtom(structuredClone(target), delta), source));
  } catch {
    return false;
  }
}
const fixtures = JSON.parse(readFileSync(0, 'utf8'));
const failed = Object.keys(fixtures).filter(key => !matches(fixtures[key]));
console.log(JSON.stringify(failed));
if (process.argv.includes('--require') && failed.length) process.exitCode = 1;
