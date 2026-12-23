import type { WebModule } from './common/module.ts';
import { sortModules } from './common/module.ts';
import './workspace.css';

const found = sortModules(
  import.meta.glob<{ default: WebModule }>('./modules/*/module.tsx', { eager: true }),
);

export function App({ modules = found }: { modules?: WebModule[] }) {
  return (
    <main>
      <header className="brand">
        <svg width="32" height="32" viewBox="0 0 32 32" fill="none" aria-hidden="true">
          <rect x="1" y="1" width="30" height="30" rx="9" fill="#26473f" />
          <path
            d="M8 9h16v11H14l-5 4v-4H8z"
            stroke="#fff"
            strokeWidth="1.7"
            strokeLinejoin="round"
          />
          <path d="m13 14 2 2 4-4" stroke="#a2e3bf" strokeWidth="1.9" strokeLinecap="round" />
        </svg>
        <h1>Review sessions</h1>
      </header>
      {modules.map(({ title, Component }) => (
        <section key={title} aria-label={title}>
          <Component />
        </section>
      ))}
    </main>
  );
}
