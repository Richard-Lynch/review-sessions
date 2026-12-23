import type { WebModule } from '../../common/module.ts';
import { httpSessionsApi } from './adapters/httpSessionsApi.ts';
import { SessionsPage } from './ui/SessionsPage.tsx';

const connect = httpSessionsApi();

const module: WebModule = {
  title: 'Sessions',
  Component: () => <SessionsPage connect={connect} />,
};

export default module;
