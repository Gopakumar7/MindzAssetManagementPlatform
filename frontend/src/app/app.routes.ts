import { Routes } from '@angular/router';

import { authenticatedGuard } from './auth/auth.guard';

export const routes: Routes = [
  {
    path: 'login',
    loadComponent: () =>
      import('./components/auth/login.component').then((m) => m.LoginComponent),
  },
  {
    path: 'invite',
    loadComponent: () =>
      import('./components/auth/invitation.component').then((m) => m.InvitationComponent),
  },
  {
    path: 'forgot-password',
    loadComponent: () =>
      import('./components/auth/forgot-password.component').then((m) => m.ForgotPasswordComponent),
  },
  {
    path: 'reset-password',
    loadComponent: () =>
      import('./components/auth/reset-password.component').then((m) => m.ResetPasswordComponent),
  },
  {
    path: 'status',
    loadComponent: () =>
      import('./components/status/status.component').then((m) => m.StatusComponent),
  },
  {
    path: 'finance',
    canActivate: [authenticatedGuard],
    loadComponent: () =>
      import('./components/finance/finance-workspace.component').then(
        (m) => m.FinanceWorkspaceComponent
      ),
  },
  {
    path: '',
    canActivate: [authenticatedGuard],
    loadChildren: () =>
      import('./features/registry/registry.routes').then((m) => m.REGISTRY_ROUTES),
  },
  { path: '**', redirectTo: '' },
];
