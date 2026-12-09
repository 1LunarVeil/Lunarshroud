import { useQuery } from '@tanstack/react-query';
import { runtimesApi, systemApi } from '@/lib/api';
import { translate } from '@/lib/i18n';
import { LoadingState, SectionHeader } from '@/components/ui/Feedback';

/** About: version, runtime facts, and the engine builds a bug report needs. */
export function AboutTab() {
  const paths = useQuery({ queryKey: ['system', 'paths'], queryFn: systemApi.paths });
  /*
    The reference apps' About page lists the actual engine versions next to the
    app version (Unsloth: "llama.cpp 版本 / audio.cpp 版本"). We had that data in
    the runtime registry and rendered it three sections away in System; stating it
    here is what lets a bug report say "built against b4123", not "latest".
  */
  const runtimes = useQuery({ queryKey: ['runtimes'], queryFn: runtimesApi.list });
  const runtimeList = runtimes.data?.runtimes ?? [];

  return (
    <div className="flex flex-col gap-4">
      <SectionHeader
        title={translate('settings.catAbout')}
        description={translate('settings.aboutSubtitle')}
      />
      {paths.isPending ? <LoadingState label={translate('settings.loading')} /> : null}
      {paths.data ? (
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-[length:var(--text-xs)]">
          {[
            ['settings.devVersion', `${paths.data.app_version}${paths.data.frozen ? ' · packaged' : ' · source'}`],
            ['settings.devPlatform', paths.data.platform],
            ['settings.devPython', paths.data.python_version],
            ['settings.devDataDir', paths.data.data_dir],
            ['settings.devLogsDir', paths.data.logs_dir],
            ['settings.devBackendConfig', paths.data.config_file],
            ['settings.devLauncherPort', String(paths.data.listening_port ?? paths.data.configured_port ?? '')],
          ].map(([labelKey, value]) => (
            <div key={String(labelKey)} className="contents">
              <dt className="text-[var(--text-tertiary)]">{translate(String(labelKey))}</dt>
              <dd className="break-anywhere font-mono text-[var(--text)]">{String(value ?? '')}</dd>
            </div>
          ))}
        </dl>
      ) : null}

      {runtimeList.length ? (
        <section className="flex flex-col gap-2 border-t border-[var(--border)] pt-4">
          <p className="text-[length:var(--text-xs)] font-medium text-[var(--text-secondary)]">
            {translate('settings.systemRuntimes')}
          </p>
          <ul className="flex flex-col gap-1 text-[length:var(--text-xs)]">
            {runtimeList.map((runtime) => (
              <li key={runtime.id} className="flex flex-wrap items-baseline gap-x-2">
                <span className="font-medium">{runtime.display_name || runtime.id}</span>
                <span className="break-anywhere font-mono text-[var(--text-tertiary)]">
                  {runtime.version || '—'}
                  {runtime.build_text ? ` · ${runtime.build_text}` : ''}
                </span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

    </div>
  );
}

export { LoadingState };
