import type { BugResolution, ReviewAction } from '../../../lib/types';

export type TextMode = Exclude<ReviewAction, 'accept' | 'ready' | 'backlog'>;
export const textModes: Record<TextMode, { open: string; label: string; submit: string; help: string }> = {
  answer: { open: 'Answer', label: 'Your answer', submit: 'Send answer', help: 'The worker keeps its claim. Answering never starts or takes over work.' },
  changes: { open: 'Request changes', label: 'What needs to change?', submit: 'Block and send feedback', help: 'Records your feedback and moves the task to Blocked in one step.' },
  continue: { open: 'Hand to another worker', label: 'Why should another worker continue?', submit: 'Confirm handover', help: 'Turns this review into a continuation that a fresh worker can pick up.' },
  cancel: { open: 'Withdraw request', label: 'Why withdraw this request?', submit: 'Confirm withdrawal', help: 'Closes the request without a decision on the work.' },
  recover: { open: 'End this claim', label: 'Reason for ending this claim', submit: 'End claim now', help: 'The current worker must stop. Only this claim ends: the task stays where it is and nothing is completed.' },
  convert_review: { open: 'Convert to review', label: 'Reason for converting', submit: 'Confirm conversion', help: 'Ends the held claim and opens a review request from this handoff.' },
  convert_continuation: { open: 'Convert to continuation', label: 'Reason for converting', submit: 'Confirm conversion', help: 'Ends the held claim and lets a fresh worker continue from this handoff.' }
};
// A duplicate needs the original issue, which only the task details collect.
export const resolutions: BugResolution[] = ['fixed', 'not_planned', 'cannot_reproduce', 'works_as_designed'];
