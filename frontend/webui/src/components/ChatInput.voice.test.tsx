import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { ChatInput } from './ChatInput';
import { ReplyActions } from './ReplyActions';
import { _resetVoiceStatusForTests } from '../hooks/useVoiceStatus';
import { useUiStore, _resetUiStoreForTests } from '../stores/uiStore';
import { useVoiceStore, _resetVoiceStoreForTests } from '../stores/voiceStore';

const { voiceState, transcribeMock, startRecordingMock, recording } = vi.hoisted(() => {
  const recording = { stop: vi.fn(async () => new Blob(['wav'], { type: 'audio/wav' })), cancel: vi.fn() };
  return {
    voiceState: { status: { enabled: true, call_mode: true } },
    transcribeMock: vi.fn(async () => ({ text: 'neun Komma fünf Gigahertz', duration_ms: 1200, processing_ms: 90 })),
    startRecordingMock: vi.fn(() => recording),
    recording,
  };
});

vi.mock('../lib/voice/voiceApi', () => ({
  VOICE_OFF: { enabled: false, call_mode: false },
  fetchVoiceStatus: async () => voiceState.status,
  transcribe: transcribeMock,
  speak: vi.fn(async () => null),
}));
vi.mock('../lib/voice/recorder', () => ({
  MIC_CONSTRAINTS: { audio: true },
  startRecording: startRecordingMock,
}));
vi.mock('../lib/api', () => ({ uploadDocument: vi.fn(), cancelUpload: vi.fn(), startDeepResearch: vi.fn() }));

const getUserMedia = vi.fn();
Object.defineProperty(navigator, 'mediaDevices', { value: { getUserMedia }, configurable: true });

function renderInput(onSend = vi.fn()) {
  render(<ChatInput onSend={onSend} onStop={() => {}} isStreaming={false} persona={null} conversationId="conv-1" />);
  return onSend;
}

const composer = () => screen.getByTestId('composer-textarea') as HTMLTextAreaElement;

beforeEach(() => {
  _resetVoiceStatusForTests();
  _resetUiStoreForTests();
  _resetVoiceStoreForTests();
  voiceState.status = { enabled: true, call_mode: true };
  getUserMedia.mockReset().mockResolvedValue({ getTracks: () => [] });
  transcribeMock.mockClear();
  startRecordingMock.mockClear();
  recording.stop.mockClear();
  recording.cancel.mockClear();
});

describe('voice gating', () => {
  it('shows no voice controls when voice is off', async () => {
    voiceState.status = { enabled: false, call_mode: false };
    renderInput();
    render(<ReplyActions content="A reply." replyNumber={1} latest canReport={false} />);
    // Let the status request settle before asserting absence.
    await act(async () => {});
    expect(screen.queryByTestId('composer-mic')).not.toBeInTheDocument();
    expect(screen.queryByTestId('composer-call')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Read aloud' })).not.toBeInTheDocument();
  });

  it('shows dictation, call and read aloud when voice is on', async () => {
    renderInput();
    render(<ReplyActions content="A reply." replyNumber={1} latest canReport={false} />);
    expect(await screen.findByRole('button', { name: 'Dictate' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Start voice call' })).toBeInTheDocument();
    // Another component, with its own request for the voice status.
    expect(await screen.findByRole('button', { name: 'Read aloud' })).toBeInTheDocument();
  });

  it('hides the call button when call mode is off', async () => {
    voiceState.status = { enabled: true, call_mode: false };
    renderInput();
    await screen.findByRole('button', { name: 'Dictate' });
    expect(screen.queryByTestId('composer-call')).not.toBeInTheDocument();
  });

  it('the call button opens the call', async () => {
    renderInput();
    fireEvent.click(await screen.findByRole('button', { name: 'Start voice call' }));
    expect(useVoiceStore.getState().callOpen).toBe(true);
    // Kept (disabled) so focus can return to it when the call closes.
    expect(screen.getByTestId('composer-call')).toBeDisabled();
  });

  it('hides read aloud while a call is open (the call speaks its own answers)', async () => {
    render(<ReplyActions content="A reply." replyNumber={1} latest canReport={false} />);
    expect(await screen.findByRole('button', { name: 'Read aloud' })).toBeInTheDocument();
    act(() => useVoiceStore.setState({ callOpen: true }));
    expect(screen.queryByRole('button', { name: 'Read aloud' })).not.toBeInTheDocument();
  });
});

describe('dictation', () => {
  it('records, shows the clock, and puts the transcript at the caret without sending', async () => {
    const onSend = renderInput();
    fireEvent.change(composer(), { target: { value: 'Messung bei Ende' } });
    composer().setSelectionRange(11, 11);

    fireEvent.click(await screen.findByRole('button', { name: 'Dictate' }));
    const stop = await screen.findByRole('button', { name: 'Stop dictation' });
    expect(stop).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('dictation-clock')).toHaveTextContent('0:00');
    expect(getUserMedia).toHaveBeenCalledTimes(1);
    expect(startRecordingMock).toHaveBeenCalledTimes(1);

    fireEvent.click(stop);
    await waitFor(() => expect(composer().value).toBe('Messung bei neun Komma fünf Gigahertz Ende'));
    expect(transcribeMock).toHaveBeenCalledWith(expect.any(Blob));
    expect(onSend).not.toHaveBeenCalled();
    expect(await screen.findByRole('button', { name: 'Dictate' })).toBeEnabled();
  });

  it('says so when microphone access is denied', async () => {
    getUserMedia.mockRejectedValue(new DOMException('denied', 'NotAllowedError'));
    renderInput();
    fireEvent.click(await screen.findByRole('button', { name: 'Dictate' }));
    await waitFor(() => expect(useUiStore.getState().toast).toMatch(/Microphone access was denied/));
    expect(startRecordingMock).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Dictate' })).toBeEnabled();
  });

  it('reports a failed transcription and leaves the input alone', async () => {
    transcribeMock.mockRejectedValueOnce(new Error('Transcription failed. Please try again.'));
    renderInput();
    fireEvent.change(composer(), { target: { value: 'kept' } });
    fireEvent.click(await screen.findByRole('button', { name: 'Dictate' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Stop dictation' }));
    await waitFor(() => expect(useUiStore.getState().toast).toBe('Transcription failed. Please try again.'));
    expect(composer().value).toBe('kept');
  });

  it('stops by itself just short of two minutes, cutting the clip to the limit', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] });
    try {
      renderInput();
      await act(async () => {});
      fireEvent.click(screen.getByRole('button', { name: 'Dictate' }));
      await act(async () => {});
      expect(screen.getByRole('button', { name: 'Stop dictation' })).toBeInTheDocument();
      await act(async () => { vi.advanceTimersByTime(61_000); });
      expect(screen.getByTestId('dictation-clock')).toHaveTextContent('1:01');
      expect(recording.stop).not.toHaveBeenCalled();
      await act(async () => { vi.advanceTimersByTime(56_500); });
      expect(recording.stop).not.toHaveBeenCalled();
      await act(async () => { vi.advanceTimersByTime(750); });
      expect(recording.stop).toHaveBeenCalledTimes(1);
      expect(recording.stop).toHaveBeenCalledWith(120);
    } finally {
      vi.useRealTimers();
    }
    await waitFor(() => expect(composer().value).toBe('neun Komma fünf Gigahertz'));
  });

  it('releases the microphone when the composer goes away mid-recording', async () => {
    const { unmount } = render(<ChatInput onSend={() => {}} onStop={() => {}} isStreaming={false} persona={null} conversationId="conv-1" />);
    fireEvent.click(await screen.findByRole('button', { name: 'Dictate' }));
    await screen.findByRole('button', { name: 'Stop dictation' });
    unmount();
    expect(recording.cancel).toHaveBeenCalledTimes(1);
    expect(transcribeMock).not.toHaveBeenCalled();
  });
});
