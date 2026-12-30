import { useMutation, useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import { translate, localizeBackendError } from '@/lib/i18n';
import { systemApi } from '@/lib/api';
import type { AppConfig } from '@/lib/api/types';
import { Button } from '@/components/ui/Button';
import { Field, Input, Switch } from '@/components/ui/Input';
import { LoadingState, SectionHeader } from '@/components/ui/Feedback';
import { useConfigForm, SaveRow } from '@/features/settings/useConfigForm';
import { SEARCH_PROVIDERS } from '@/features/settings/tabs/SystemTab';

/**
 * Web search: a **provider catalogue**, the way the reference apps do it.
 *
 * This used to be the last block of the System tab, below hardware monitoring,
 * the data directory, the runtime registry and the engine registry — i.e. three
 * screens down in the one section a user opens to look at their GPU. Search is a
 * *chat capability*, not a system fact, so it now has its own entry under
 * "capabilities" and the search box finds it by "搜索 / search / tavily / …".
 *
 * The previous shape asked the user to stand up a SearXNG instance and paste its
 * URL before the feature did anything — a headline capability that was unusable out
 * of the box. The user's correction: 数据保存在本地，不意味着不能从外界获取信息.
 *
 * So the block offers the same list Cherry Studio / Unsloth Studio offer:
 * Bing web search (no key), Wikipedia, DuckDuckGo, a SearXNG you run, Tavily
 * (API key), or any compatible JSON endpoint. The endpoint/key rows appear **only
 * for the providers that need them** —
 * a form that always shows four fields makes every choice look equally demanding.
 *
 * The copy still states plainly which host a query goes to, because "my search went
 * somewhere I did not choose" is the failure this block has to prevent.
 */
export function WebSearchTab() {
  const client = useQueryClient();
  const { draft, patch, save, saving, dirty, config } = useConfigForm('search');
  // The stored key is never sent to the page (`web_search_api_key` comes back
  // blank, like `api_server_key`). The boolean is the only fact the form may use;
  // an empty input therefore means "keep", not "clear".
  const keyConfigured = Boolean(config.data?.web_search_key_configured);
  const clearKey = useMutation({
    mutationFn: () => systemApi.clearWebSearchKey(),
    onSuccess: () => {
      patch({ web_search_api_key: '' });
      void client.invalidateQueries({ queryKey: ['system', 'config'] });
      toast.success(translate('settings.webSearchApiKeyCleared'));
    },
    onError: (error) =>
      toast.error(localizeBackendError(error instanceof Error ? error.message : error)),
  });
  // A null body would make the "every section renders" sweep see an empty pane;
  // a loading line keeps the tab honest while the config query is in flight.
  if (config.isPending || !draft) return <LoadingState label={translate('settings.loading')} />;
  const provider = String(draft.web_search_provider ?? 'bing');
  const info =
    SEARCH_PROVIDERS.find((item) => item.id === provider) ?? SEARCH_PROVIDERS[0];

  return (
    <div className="flex flex-col gap-4">
      <SectionHeader
        title={translate('settings.catWebSearch')}
        description={translate('settings.webSearchDesc')}
      />
      <Switch
        checked={Boolean(draft.web_search_enabled)}
        onCheckedChange={(next) => patch({ web_search_enabled: next })}
        label={translate('settings.webSearchEnable')}
        description={translate('settings.webSearchEnableHelp')}
      />
      <Switch
        checked={Boolean(draft.web_tools_auto_approve)}
        onCheckedChange={(next) => patch({ web_tools_auto_approve: next })}
        label={translate('settings.webToolsAutoApprove')}
        description={translate('settings.webToolsAutoApproveHelp')}
      />
      <Field
        label={translate('settings.webSearchProvider')}
        hint={translate('settings.webSearchProviderHelp')}
        htmlFor="settings-web-search-provider"
      >
        <select
          id="settings-web-search-provider"
          data-testid="web-search-provider"
          value={provider}
          onChange={(event) =>
            patch({ web_search_provider: event.target.value as AppConfig['web_search_provider'] })
          }
          className="h-[var(--control-h)] w-full rounded-[var(--radius-md)] border border-[var(--border-control)] bg-[var(--surface)] px-2 text-[length:var(--text-sm)]"
        >
          {SEARCH_PROVIDERS.map((item) => (
            <option key={item.id} value={item.id}>
              {translate(item.labelKey)}
            </option>
          ))}
        </select>
      </Field>
      {info.needsEndpoint ? (
        <Field
          label={translate('settings.webSearchEndpoint')}
          hint={translate('settings.webSearchEndpointHelp')}
          htmlFor="settings-web-search-endpoint"
        >
          <Input
            id="settings-web-search-endpoint"
            value={draft.web_search_endpoint}
            placeholder="http://127.0.0.1:8080"
            onChange={(event) => patch({ web_search_endpoint: event.target.value })}
            className="font-mono"
          />
        </Field>
      ) : null}
      {/* Show the row when the provider needs a key **or** a key is already stored:
          after switching away from Tavily the old secret must still be clearable. */}
      {info.needsKey || keyConfigured ? (
        <Field
          label={translate('settings.webSearchApiKey')}
          hint={translate('settings.webSearchApiKeyKeepHint')}
          htmlFor="settings-web-search-key"
        >
          <div className="flex flex-col gap-2">
            <p
              className="text-[length:var(--text-xs)] text-[var(--text-secondary)]"
              data-testid="web-search-key-state"
            >
              {keyConfigured
                ? translate('settings.webSearchApiKeySet')
                : translate('settings.webSearchApiKeyUnset')}
            </p>
            <div className="flex gap-2">
              <Input
                id="settings-web-search-key"
                type="password"
                autoComplete="new-password"
                value={draft.web_search_api_key}
                placeholder={
                  keyConfigured
                    ? translate('settings.webSearchApiKeySet')
                    : 'tvly-…'
                }
                onChange={(event) => patch({ web_search_api_key: event.target.value })}
                className="font-mono"
              />
              {keyConfigured ? (
                <Button
                  variant="dangerGhost"
                  size="sm"
                  data-testid="web-search-key-clear"
                  loading={clearKey.isPending}
                  onClick={() => clearKey.mutate()}
                >
                  {translate('settings.webSearchApiKeyClear')}
                </Button>
              ) : null}
            </div>
          </div>
        </Field>
      ) : null}
      <div className="grid gap-3 sm:grid-cols-2">
        <Field
          label={translate('settings.webSearchResults')}
          hint={translate('settings.webSearchResultsHelp')}
          htmlFor="settings-web-search-results"
        >
          <Input
            id="settings-web-search-results"
            type="number"
            min={1}
            max={10}
            value={draft.web_search_max_results}
            onChange={(event) => patch({ web_search_max_results: Number(event.target.value) })}
          />
        </Field>
        <Field
          label={translate('settings.webSearchTimeout')}
          htmlFor="settings-web-search-timeout"
        >
          <Input
            id="settings-web-search-timeout"
            type="number"
            min={1}
            /* 60, not 120: `core/web_search.py` clamps to MAX_TIMEOUT_SECONDS = 60,
               so a 120 field would let the user pick a value the backend refuses. */
            max={60}
            value={draft.web_search_timeout_seconds}
            onChange={(event) => patch({ web_search_timeout_seconds: Number(event.target.value) })}
          />
        </Field>
      </div>
      <SaveRow onSave={() => void save()} saving={saving} dirty={dirty} />
    </div>
  );
}
