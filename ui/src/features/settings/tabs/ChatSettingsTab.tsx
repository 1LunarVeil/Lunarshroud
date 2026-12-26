import { translate } from '@/lib/i18n';
import { useConfigForm, SaveRow } from '@/features/settings/useConfigForm';
import { Field, Input, Switch, Textarea } from '@/components/ui/Input';
import { SectionHeader } from '@/components/ui/Feedback';
import { MemoryEditor } from '@/features/settings/tabs/MemoryEditor';
import { SkillSettings } from '@/features/settings/tabs/SkillSettings';

/**
 * Chat preferences.
 *
 * The three-state `chat_reasoning` control is the one that changed behaviour in
 * this round: it was already a config key and already persisted, but `ChatThread`
 * hard-coded `"auto"` for every message, so changing it did nothing.
 */

/**
 * The segmented-button class used by every closed-set control here.
 *
 * One helper, not eight copies: the eight inline versions were identical except
 * for the value they compared, which is exactly the kind of duplication that
 * drifts (one of them had already lost its focus ring).
 */
function segmentClass(active: boolean): string {
  return (
    'min-h-[var(--control-h)] flex-1 rounded-[var(--radius-md)] border px-2 text-[length:var(--text-xs)] ' +
    'focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-[var(--border-focus)] ' +
    (active
      ? 'border-[var(--accent)] bg-[var(--accent-subtle)] font-medium text-[var(--accent-text)]'
      : 'border-[var(--border-control)] text-[var(--text-secondary)] hover:bg-[var(--hover)]')
  );
}
export function ChatSettingsTab() {
  const { draft, patch, save, saving, dirty, config } = useConfigForm('chat');
  if (config.isPending || !draft) {
    return <SectionHeader title={translate('settings.catChat')} />;
  }

  return (
    <div className="flex flex-col gap-5">
      <SectionHeader
        title={translate('settings.catChat')}
        description={translate('settings.chatSubtitle')}
      />

      <Field
        label={translate('settings.chatReasoning')}
        hint={translate('settings.chatReasoningHelp')}
        htmlFor="settings-chat-reasoning"
      >
        <div className="flex gap-2">
          {(
            [
              ['auto', 'settings.chatReasoningAuto'],
              ['expand', 'settings.chatReasoningExpand'],
              ['collapse', 'settings.chatReasoningCollapse'],
            ] as const
          ).map(([value, key]) => {
            const active = (draft.chat_reasoning ?? 'auto') === value;
            return (
              <button
                key={value}
                type="button"
                id={value === 'auto' ? 'settings-chat-reasoning' : undefined}
                aria-pressed={active}
                onClick={() => patch({ chat_reasoning: value })}
                className={
                  'min-h-[var(--control-h)] flex-1 rounded-[var(--radius-md)] border px-2 text-[length:var(--text-xs)] ' +
                  (active
                    ? 'border-[var(--accent)] bg-[var(--accent-subtle)] font-medium text-[var(--accent-text)]'
                    : 'border-[var(--border-control)] text-[var(--text-secondary)] hover:bg-[var(--hover)]')
                }
              >
                {translate(key)}
              </button>
            );
          })}
        </div>
      </Field>

      {/*
        Display preferences for the composer and the transcript. Both are stored in
        the backend config rather than localStorage: a layout habit should not be
        lost by clearing the webview cache, and the same reasoning applies to the
        sidebar widths stored a few fields above.
      */}
      <Field
        label={translate('settings.chatSendKey')}
        hint={translate('settings.chatSendKeyHelp')}
        htmlFor="settings-chat-send-key"
      >
        <div className="flex gap-2">
          {(
            [
              ['enter', 'settings.chatSendKeyEnter'],
              ['ctrl-enter', 'settings.chatSendKeyCtrlEnter'],
            ] as const
          ).map(([value, key]) => {
            const active = (draft.chat_send_key ?? 'enter') === value;
            return (
              <button
                key={value}
                type="button"
                id={value === 'enter' ? 'settings-chat-send-key' : undefined}
                aria-pressed={active}
                onClick={() => patch({ chat_send_key: value })}
                className={
                  'min-h-[var(--control-h)] flex-1 rounded-[var(--radius-md)] border px-2 text-[length:var(--text-xs)] ' +
                  (active
                    ? 'border-[var(--accent)] bg-[var(--accent-subtle)] font-medium text-[var(--accent-text)]'
                    : 'border-[var(--border-control)] text-[var(--text-secondary)] hover:bg-[var(--hover)]')
                }
              >
                {translate(key)}
              </button>
            );
          })}
        </div>
      </Field>

      <Field
        label={translate('settings.chatShowStats')}
        hint={translate('settings.chatShowStatsHelp')}
        htmlFor="settings-chat-show-stats"
      >
        <div className="flex gap-2">
          {(
            [
              ['always', 'settings.chatShowStatsAlways'],
              ['never', 'settings.chatShowStatsNever'],
            ] as const
          ).map(([value, key]) => {
            const active = (draft.chat_show_stats ?? 'always') === value;
            return (
              <button
                key={value}
                type="button"
                id={value === 'always' ? 'settings-chat-show-stats' : undefined}
                aria-pressed={active}
                onClick={() => patch({ chat_show_stats: value })}
                className={
                  'min-h-[var(--control-h)] flex-1 rounded-[var(--radius-md)] border px-2 text-[length:var(--text-xs)] ' +
                  (active
                    ? 'border-[var(--accent)] bg-[var(--accent-subtle)] font-medium text-[var(--accent-text)]'
                    : 'border-[var(--border-control)] text-[var(--text-secondary)] hover:bg-[var(--hover)]')
                }
              >
                {translate(key)}
              </button>
            );
          })}
        </div>
      </Field>

      <Switch
        checked={Boolean(draft.chat_show_timestamps)}
        onCheckedChange={(next) => patch({ chat_show_timestamps: next })}
        label={translate('settings.chatShowTimestamps')}
        description={translate('settings.chatShowTimestampsHelp')}
      />

      {/*
        New in 2.1.1. Everything below is a closed set or a boolean in
        `validate_config`; a free-text field here would let the UI render a value
        the backend then rejects with 400.
      */}
      <Field
        label={translate('settings.chatQueueMode')}
        hint={translate('settings.chatQueueModeHelp')}
        htmlFor="settings-chat-queue-mode"
      >
        <div className="flex gap-2">
          {(
            [
              ['queue', 'settings.chatQueueModeQueue'],
              ['steer', 'settings.chatQueueModeSteer'],
            ] as const
          ).map(([value, key]) => {
            const active = (draft.chat_queue_mode ?? 'queue') === value;
            return (
              <button
                key={value}
                type="button"
                id={value === 'queue' ? 'settings-chat-queue-mode' : undefined}
                aria-pressed={active}
                onClick={() => patch({ chat_queue_mode: value })}
                className={segmentClass(active)}
              >
                {translate(key)}
              </button>
            );
          })}
        </div>
      </Field>

      <Field
        label={translate('settings.chatAutoScroll')}
        hint={translate('settings.chatAutoScrollHelp')}
        htmlFor="settings-chat-auto-scroll"
      >
        <div className="flex gap-2">
          {(
            [
              ['auto', 'settings.chatAutoScrollAuto'],
              ['manual', 'settings.chatAutoScrollManual'],
            ] as const
          ).map(([value, key]) => {
            const active = (draft.chat_auto_scroll ?? 'auto') === value;
            return (
              <button
                key={value}
                type="button"
                id={value === 'auto' ? 'settings-chat-auto-scroll' : undefined}
                aria-pressed={active}
                onClick={() => patch({ chat_auto_scroll: value })}
                className={segmentClass(active)}
              >
                {translate(key)}
              </button>
            );
          })}
        </div>
      </Field>

      <Field
        label={translate('settings.chatStatsMode')}
        hint={translate('settings.chatStatsModeHelp')}
        htmlFor="settings-chat-stats-mode"
      >
        <div className="flex gap-2">
          {(
            [
              ['done', 'settings.chatStatsModeDone'],
              ['live', 'settings.chatStatsModeLive'],
            ] as const
          ).map(([value, key]) => {
            const active = (draft.chat_stats_mode ?? 'done') === value;
            return (
              <button
                key={value}
                type="button"
                id={value === 'done' ? 'settings-chat-stats-mode' : undefined}
                aria-pressed={active}
                onClick={() => patch({ chat_stats_mode: value })}
                className={segmentClass(active)}
              >
                {translate(key)}
              </button>
            );
          })}
        </div>
      </Field>

      <Field
        label={translate('settings.chatToolDisplay')}
        hint={translate('settings.chatToolDisplayHelp')}
        htmlFor="settings-chat-tool-display"
      >
        <div className="flex gap-2">
          {(
            [
              ['collapse', 'settings.chatToolDisplayCollapse'],
              ['expand', 'settings.chatToolDisplayExpand'],
              ['streaming', 'settings.chatToolDisplayStreaming'],
            ] as const
          ).map(([value, key]) => {
            const active = (draft.chat_tool_display ?? 'collapse') === value;
            return (
              <button
                key={value}
                type="button"
                id={value === 'collapse' ? 'settings-chat-tool-display' : undefined}
                aria-pressed={active}
                onClick={() => patch({ chat_tool_display: value })}
                className={segmentClass(active)}
              >
                {translate(key)}
              </button>
            );
          })}
        </div>
      </Field>

      <Field
        label={translate('settings.chatWidth')}
        hint={translate('settings.chatWidthHelp')}
        htmlFor="settings-chat-width"
      >
        <div className="flex gap-2">
          {(
            [
              ['narrow', 'settings.chatWidthNarrow'],
              ['default', 'settings.chatWidthDefault'],
              ['wide', 'settings.chatWidthWide'],
              ['full', 'settings.chatWidthFull'],
            ] as const
          ).map(([value, key]) => {
            const active = (draft.chat_width ?? 'default') === value;
            return (
              <button
                key={value}
                type="button"
                id={value === 'default' ? 'settings-chat-width' : undefined}
                aria-pressed={active}
                onClick={() => patch({ chat_width: value })}
                className={segmentClass(active)}
              >
                {translate(key)}
              </button>
            );
          })}
        </div>
      </Field>

      <Field
        label={translate('settings.chatComposerPosition')}
        hint={translate('settings.chatComposerPositionHelp')}
        htmlFor="settings-chat-composer-position"
      >
        <div className="flex gap-2">
          {(
            [
              ['bottom', 'settings.chatComposerBottom'],
              ['top', 'settings.chatComposerTop'],
            ] as const
          ).map(([value, key]) => {
            const active = (draft.chat_composer_position ?? 'bottom') === value;
            return (
              <button
                key={value}
                type="button"
                id={value === 'bottom' ? 'settings-chat-composer-position' : undefined}
                aria-pressed={active}
                onClick={() => patch({ chat_composer_position: value })}
                className={segmentClass(active)}
              >
                {translate(key)}
              </button>
            );
          })}
        </div>
      </Field>

      <Field
        label={translate('settings.chatPasteThreshold')}
        hint={translate('settings.chatPasteThresholdHelp')}
        htmlFor="settings-chat-paste-threshold"
      >
        <Input
          id="settings-chat-paste-threshold"
          type="number"
          min={0}
          max={200000}
          step={500}
          value={draft.chat_paste_threshold ?? 4000}
          onChange={(event) => {
            const next = Number(event.target.value);
            if (Number.isFinite(next) && next >= 0 && next <= 200000) {
              patch({ chat_paste_threshold: Math.trunc(next) });
            }
          }}
        />
      </Field>

      {/*
        Context management (2.2.1). Every value here is validated by
        `validate_config`, and the *backend* is what applies them: the global
        prompt is never sent by the page, so there is no second copy to drift.
        The numbers are clamped client-side only so a typed value cannot turn
        into a 400 after Save.
      */}
      <Field
        label={translate('settings.globalSystemPrompt')}
        hint={translate('settings.globalSystemPromptHelp')}
        htmlFor="settings-global-system-prompt"
      >
        <Textarea
          id="settings-global-system-prompt"
          rows={4}
          maxLength={20000}
          value={draft.global_system_prompt ?? ''}
          onChange={(event) => patch({ global_system_prompt: event.target.value })}
        />
      </Field>

      <div className="grid gap-3 sm:grid-cols-2">
        <Field
          label={translate('settings.contextMaxMessages')}
          hint={translate('settings.contextMaxMessagesHelp')}
          htmlFor="settings-context-max-messages"
        >
          <Input
            id="settings-context-max-messages"
            type="number"
            min={0}
            max={500}
            value={draft.context_max_messages ?? 0}
            onChange={(event) => {
              const next = Number(event.target.value);
              if (Number.isFinite(next) && next >= 0 && next <= 500) {
                patch({ context_max_messages: Math.trunc(next) });
              }
            }}
          />
        </Field>
        <Field
          label={translate('settings.contextTruncatePercent')}
          hint={translate('settings.contextTruncatePercentHelp')}
          htmlFor="settings-context-truncate-percent"
        >
          <Input
            id="settings-context-truncate-percent"
            type="number"
            min={0}
            max={90}
            value={draft.context_truncate_percent ?? 0}
            onChange={(event) => {
              const next = Number(event.target.value);
              if (Number.isFinite(next) && next >= 0 && next <= 90) {
                patch({ context_truncate_percent: Math.trunc(next) });
              }
            }}
          />
        </Field>
        <Field
          label={translate('settings.contextCompressModel')}
          hint={translate('settings.contextCompressModelHelp')}
          htmlFor="settings-context-compress-model"
        >
          <Input
            id="settings-context-compress-model"
            type="text"
            maxLength={256}
            value={draft.context_compress_model ?? ''}
            onChange={(event) => patch({ context_compress_model: event.target.value })}
          />
        </Field>
        <Field
          label={translate('settings.contextCompressThreshold')}
          hint={translate('settings.contextCompressThresholdHelp')}
          htmlFor="settings-context-compress-threshold"
        >
          <Input
            id="settings-context-compress-threshold"
            type="number"
            min={1}
            max={100}
            value={draft.context_compress_threshold ?? 80}
            onChange={(event) => {
              const next = Number(event.target.value);
              if (Number.isFinite(next) && next >= 1 && next <= 100) {
                patch({ context_compress_threshold: Math.trunc(next) });
              }
            }}
          />
        </Field>
        <Field
          label={translate('settings.firstTokenTimeout')}
          hint={translate('settings.firstTokenTimeoutHelp')}
          htmlFor="settings-first-token-timeout"
        >
          <Input
            id="settings-first-token-timeout"
            type="number"
            min={0}
            max={600000}
            step={1000}
            value={draft.first_token_timeout_ms ?? 0}
            onChange={(event) => {
              const next = Number(event.target.value);
              if (Number.isFinite(next) && next >= 0 && next <= 600000) {
                patch({ first_token_timeout_ms: Math.trunc(next) });
              }
            }}
          />
        </Field>
        <Field
          label={translate('settings.toolOutputMaxChars')}
          hint={translate('settings.toolOutputMaxCharsHelp')}
          htmlFor="settings-tool-output-max-chars"
        >
          <Input
            id="settings-tool-output-max-chars"
            type="number"
            min={0}
            max={200000}
            step={1000}
            value={draft.tool_output_max_chars ?? 20000}
            onChange={(event) => {
              const next = Number(event.target.value);
              if (Number.isFinite(next) && next >= 0 && next <= 200000) {
                patch({ tool_output_max_chars: Math.trunc(next) });
              }
            }}
          />
        </Field>
      </div>

      <Switch
        checked={Boolean(draft.chat_show_model_name)}
        onCheckedChange={(next) => patch({ chat_show_model_name: next })}
        label={translate('settings.chatShowModelName')}
        description={translate('settings.chatShowModelNameHelp')}
      />
      <Switch
        checked={Boolean(draft.chat_show_reply_time)}
        onCheckedChange={(next) => patch({ chat_show_reply_time: next })}
        label={translate('settings.chatShowReplyTime')}
        description={translate('settings.chatShowReplyTimeHelp')}
      />
      <Switch
        checked={Boolean(draft.chat_share_draft)}
        onCheckedChange={(next) => patch({ chat_share_draft: next })}
        label={translate('settings.chatShareDraft')}
        description={translate('settings.chatShareDraftHelp')}
      />
      {/*
        `persist_instance_logs` has had copy in both dictionaries since 1.0 and no
        control anywhere: the setting was real, persisted and honoured by the
        backend, but a user could only change it by editing `config.json`.
      */}
      <Switch
        checked={draft.persist_instance_logs !== false}
        onCheckedChange={(next) => patch({ persist_instance_logs: next })}
        label={translate('settings.persistLogs')}
        description={translate('settings.persistLogsHelp')}
        id="settings-persist-logs"
      />

      {/*
        Voice moved to its own section (2026-11-29). This tab keeps chat
        *behaviour* (reasoning, send key, drafts, streaming); a voice engine and a
        TTS voice are not chat behaviour, and having them here meant scrolling past
        startup timeouts to find them.
      */}

      <div className="grid gap-3 sm:grid-cols-2">
        <Field
          label={translate('settings.startupTimeout')}
          hint={translate('settings.startupTimeoutHelp')}
          htmlFor="settings-startup-timeout"
        >
          <Input
            id="settings-startup-timeout"
            type="number"
            min={5}
            value={draft.startup_timeout}
            onChange={(event) => patch({ startup_timeout: Number(event.target.value) })}
          />
        </Field>
        <Field
          label={translate('settings.healthInterval')}
          hint={translate('settings.healthIntervalHelp')}
          htmlFor="settings-health-interval"
        >
          <Input
            id="settings-health-interval"
            type="number"
            min={100}
            value={draft.health_check_interval_ms}
            onChange={(event) => patch({ health_check_interval_ms: Number(event.target.value) })}
          />
        </Field>
        <Field
          label={translate('settings.logBuffer')}
          hint={translate('settings.logBufferHelp')}
          htmlFor="settings-log-buffer"
        >
          <Input
            id="settings-log-buffer"
            type="number"
            min={100}
            value={draft.log_buffer_lines}
            onChange={(event) => patch({ log_buffer_lines: Number(event.target.value) })}
          />
        </Field>
        <Field
          label={translate('settings.logRetention')}
          hint={translate('settings.logRetentionHelp')}
          htmlFor="settings-log-retention"
        >
          <Input
            id="settings-log-retention"
            data-testid="log-retention"
            type="number"
            min={0}
            max={3650}
            value={draft.log_retention_days}
            onChange={(event) => patch({ log_retention_days: Number(event.target.value) })}
          />
        </Field>
        <Field
          label={translate('settings.historyMax')}
          hint={translate('settings.historyMaxHelp')}
          htmlFor="settings-history-max"
        >
          <Input
            id="settings-history-max"
            type="number"
            min={100}
            value={draft.history_max_records}
            onChange={(event) => patch({ history_max_records: Number(event.target.value) })}
          />
        </Field>
        <Field
          label={translate('settings.monitorInterval')}
          hint={translate('settings.monitorIntervalHelp')}
          htmlFor="settings-monitor-interval"
        >
          <Input
            id="settings-monitor-interval"
            type="number"
            min={1}
            value={draft.monitor_interval_seconds}
            onChange={(event) => patch({ monitor_interval_seconds: Number(event.target.value) })}
          />
        </Field>
        <Field
          label={translate('settings.monitorHistory')}
          hint={translate('settings.monitorHistoryHelp')}
          htmlFor="settings-monitor-history"
        >
          <Input
            id="settings-monitor-history"
            type="number"
            min={10}
            value={draft.monitor_history_seconds}
            onChange={(event) => patch({ monitor_history_seconds: Number(event.target.value) })}
          />
        </Field>
      </div>

      <p className="text-[length:var(--text-xs)] text-[var(--text-tertiary)]">
        {translate('settings.restartHint')}
      </p>

      <div className="border-t border-[var(--border)] pt-4">
        <MemoryEditor />
      </div>

      <div className="border-t border-[var(--border)] pt-4">
        <SkillSettings />
      </div>

      <SaveRow onSave={() => void save()} saving={saving} dirty={dirty} />
    </div>
  );
}
