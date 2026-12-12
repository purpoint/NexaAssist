import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it } from 'vitest';

import { EvaluationDashboard } from './EvaluationDashboard';

it('shows recorded retrieval and lets readers inspect a different split', async () => {
  const user = userEvent.setup();
  render(<EvaluationDashboard />);

  expect(screen.getByRole('heading', { name: 'Evaluation dashboard' })).toBeInTheDocument();
  expect(screen.getByText('54.0%')).toBeInTheDocument();
  expect(screen.getByText('No provider measurements loaded.')).toBeInTheDocument();

  await user.selectOptions(screen.getByLabelText('Dataset split'), 'development');
  expect(screen.getByText('76.1%')).toBeInTheDocument();

  await user.selectOptions(screen.getByLabelText('Inspect retrieval method'), 'semantic');
  expect(screen.getByText('All labeled passages were retrieved for this method and split.')).toBeInTheDocument();
});
