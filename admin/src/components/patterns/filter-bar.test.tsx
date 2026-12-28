import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Field } from '@/schema/types';
import { FilterBar } from './filter-bar';

const fields: Field[] = [
  { name: 'q', label: 'Search', type: 'string', required: false, nullable: false },
];

afterEach(() => {
  vi.useRealTimers();
});

describe('FilterBar search debounce', () => {
  it('does not reset the debounce timer when the parent re-renders with a new onChange', () => {
    vi.useFakeTimers();
    const first = vi.fn();
    const second = vi.fn();
    const { rerender } = render(<FilterBar fields={fields} values={{}} onChange={first} />);

    fireEvent.change(screen.getByRole('searchbox', { name: 'Search' }), {
      target: { value: 'alice' },
    });

    act(() => {
      vi.advanceTimersByTime(200);
    });
    rerender(<FilterBar fields={fields} values={{}} onChange={second} />);

    act(() => {
      vi.advanceTimersByTime(100);
    });
    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledTimes(1);
    expect(second).toHaveBeenCalledWith({ q: 'alice' });
  });
});
