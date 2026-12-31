import { diff, atomizeChangeset, unatomizeChangeset, applyChangeset, revertChangeset, Operation } from '../src/jsonDiff';

describe('unatomizeChangeset', () => {

  test('unatomizeChangeset changeset', (done) => {
    const oldObject = { a: [{ b: [{ c: 'd' }] }] };
    const newObject = { a: [{ b: [{ c: 'e' }] }] };
    const diffs = diff(oldObject, newObject);

    expect(applyChangeset(oldObject, unatomizeChangeset(atomizeChangeset(diffs)))).toEqual(newObject)

    done();
  });

  test('when using an embedded key on diff', (done) => {

    const oldData = {
      characters: [
        { id: 'LUK', name: 'Luke Skywalker' },
        { id: 'LEI', name: 'Leia Organa' }
      ]
    };

    const newData = {
      characters: [
        { id: 'LUK', name: 'Luke' },
        { id: 'LEI', name: 'Leia Organa' }
      ]
    };

    const actual = atomizeChangeset(diff(oldData, newData, { embeddedObjKeys: { characters: 'id' } }))[0];
    expect(actual.path).toBe(`$.characters[?(@.id=='LUK')].name`);
    const unflattened = unatomizeChangeset(actual);


    expect(unflattened[0].key).toBe('characters')
    expect(unflattened[0].changes?.[0]?.key).toBe('LUK')

    done();
  });

  test('when using an embedded key on diff and data key has periods', (done) => {

    const oldData = {
      characters: [
        { id: 'LUK.A', name: 'Luke Skywalker' },
        { id: 'LEI.B', name: 'Leia Organa' }
      ]
    };

    const newData = {
      characters: [
        { id: 'LUK.A', name: 'Luke' },
        { id: 'LEI.B', name: 'Leia Organa' }
      ]
    };

    const difference = diff(oldData, newData, { embeddedObjKeys: { characters: 'id' } })

    const actual = atomizeChangeset(difference)[0];
    expect(actual.path).toBe(`$.characters[?(@.id=='LUK.A')].name`);

    const unflattened = unatomizeChangeset(actual);

    expect(unflattened[0].key).toBe('characters')
    expect(unflattened[0].changes?.[0]?.key).toBe('LUK.A')

    done();
  });

  test.each([
    ['a nested array', { a: [1, 2, 3] }, { a: [1] }],
    ['a root array', ['a', 'b', 'c'], ['a']],
    ['arrays in an array', [[1, 2], [3, 4, 5]], [[], [3]]],
    ['a replaced element and removed elements', { a: [1, 2, 3, 4] }, { a: [{ b: 1 }, 2] }],
    ['more than ten elements', { a: Array.from({ length: 12 }, (_, i) => i) }, { a: [] }]
  ])('removes several elements of %s', (_name, before, after) => {
    const changes = unatomizeChangeset(atomizeChangeset(diff(before, after)));

    expect(applyChangeset(structuredClone(before), changes)).toEqual(after);
    expect(revertChangeset(structuredClone(after), changes)).toEqual(before);
  });

  test('orders removals when equivalent paths use different property notation', () => {
    const before = { a: ['x', 'y', 'z'] };
    const after = { a: ['x'] };
    const [first, second] = atomizeChangeset(diff(before, after));
    const changes = unatomizeChangeset([first, { ...second, path: "$['a'][2]" }]);

    expect(applyChangeset(structuredClone(before), changes)).toEqual(after);
    expect(revertChangeset(structuredClone(after), changes)).toEqual(before);
  });

  test('orders a removal batch larger than the JavaScript function argument limit', () => {
    const count = 150_000;
    const atoms = Array.from({ length: count }, (_, index) => ({
      key: String(index),
      path: `$.a[${index}]`,
      type: Operation.REMOVE,
      value: index,
      valueType: 'Number'
    }));
    const changes = unatomizeChangeset(atoms);

    expect(changes).toHaveLength(count);
    expect(changes[0].changes?.[0]?.key).toBe(String(count - 1));
    expect(changes.at(-1)?.changes?.[0]?.key).toBe('0');
  });
});
