import { describe, it, expect } from 'vitest';

import { Tag } from '@/types';

import { sortTags } from '../tagSort';

const tags: Tag[] = [
  { name: 'Travel', count: 12 },
  { name: 'apples', count: 40 },
  { name: 'Work', count: 12 },
  { name: 'Zebra', count: 3 },
];

const names = (t: Tag[]) => t.map((x) => x.name);

describe('sortTags', () => {
  it('orders by note count, descending', () => {
    expect(names(sortTags(tags, 'count-desc'))).toEqual(['apples', 'Travel', 'Work', 'Zebra']);
  });

  it('orders by note count, ascending', () => {
    expect(names(sortTags(tags, 'count-asc'))).toEqual(['Zebra', 'Travel', 'Work', 'apples']);
  });

  it('orders mixed-case names alphabetically', () => {
    // A code-point comparison would put 'Travel' and 'Zebra' before 'apples' because
    // uppercase letters sort first; localeCompare is what makes this read alphabetically.
    expect(names(sortTags(tags, 'name-asc'))).toEqual(['apples', 'Travel', 'Work', 'Zebra']);
  });

  it('orders alphabetically in reverse', () => {
    expect(names(sortTags(tags, 'name-desc'))).toEqual(['Zebra', 'Work', 'Travel', 'apples']);
  });

  it('sorts mixed scripts by the active locale, including ties in note count', () => {
    const mixed = ['Travel', 'Работа', 'apples', 'Бележки'].map((name) => ({ name, count: 12 }));
    const expected = names(mixed).sort(new Intl.Collator().compare);

    expect(names(sortTags(mixed, 'name-asc'))).toEqual(expected);
    expect(names(sortTags(mixed, 'name-desc'))).toEqual([...expected].reverse());
    for (const order of ['count-asc', 'count-desc'] as const) {
      expect(names(sortTags(mixed, order))).toEqual(expected);
      expect(names(sortTags([...mixed].reverse(), order))).toEqual(expected);
    }
  });

  it('breaks name ties by highest count in both directions', () => {
    const sameName = [
      { name: 'Work', count: 2 },
      { name: 'Work', count: 12 },
    ];
    for (const order of ['name-asc', 'name-desc'] as const) {
      expect(sortTags(sameName, order).map((tag) => tag.count)).toEqual([12, 2]);
    }
  });

  it('does not sort the caller-owned array in place', () => {
    // `tags` is the shared cached response; reordering it would reorder the list under
    // every other component that mounts useTags.
    const input: Tag[] = [
      { name: 'b', count: 1 },
      { name: 'a', count: 2 },
    ];
    const before = names(input);
    sortTags(input, 'count-desc');
    expect(names(input)).toEqual(before);
  });
});
