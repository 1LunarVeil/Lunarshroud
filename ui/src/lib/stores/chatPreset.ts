import { create } from 'zustand';
import type { Preset } from '@/lib/api/types';

/**
 * One-shot handoff for "apply this preset to the next new conversation".
 *
 * The sidebar knows which preset the user picked but cannot create a
 * conversation itself: only `ChatPage` knows the active instance binding, the
 * pending project and the message state a new conversation must seed. So the
 * sidebar parks the preset here and asks the page to start a new chat; the
 * page's `createConversation` consumes the slot exactly once and sends the
 * preset's system prompt + generation params with `POST /api/chats`.
 *
 * A separate store rather than a field on the launch handoff keeps the two
 * unrelated handoffs (model launch vs preset choice) from overwriting each
 * other. `takePreset` clears the slot on read, so an abandoned request cannot
 * silently apply to a later, unrelated chat.
 */
interface ChatPresetHandoffState {
  pendingPreset: Preset | null;
  requestPreset: (preset: Preset) => void;
  takePreset: () => Preset | null;
}

export const useChatPresetHandoff = create<ChatPresetHandoffState>((set, get) => ({
  pendingPreset: null,
  requestPreset: (preset) => set({ pendingPreset: preset }),
  takePreset: () => {
    const value = get().pendingPreset;
    if (value !== null) set({ pendingPreset: null });
    return value;
  },
}));
