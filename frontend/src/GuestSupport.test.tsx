import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it } from 'vitest';
import { GuestSupport } from './GuestSupport';

it('answers a visitor from the sample handbook and handles a missing passage', async () => {
  const user = userEvent.setup();
  render(<GuestSupport />);
  await user.click(screen.getByRole('button', { name: /Shipping & delivery/ }));
  await user.click(screen.getByRole('button', { name: 'Ask the handbook' }));
  expect(screen.getByText(/3 to 5 business days/)).toBeInTheDocument();
  expect(screen.getByText(/Source · Support handbook/)).toBeInTheDocument();
  const field = screen.getByLabelText('Your question');
  await user.clear(field);
  await user.type(field, 'What is the weather?');
  await user.click(screen.getByRole('button', { name: 'Ask the handbook' }));
  expect(screen.getByText(/no matching passage/)).toBeInTheDocument();
});
