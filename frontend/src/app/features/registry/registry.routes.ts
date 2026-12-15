import { Routes } from '@angular/router';
import type { ViewName } from '../../components/registry/registry.component';

export const REGISTRY_FEATURE_VIEWS: readonly ViewName[] = [
  'dashboard',
  'alerts',
  'assets',
  'transfers',
  'reports',
  'procurement',
  'maintenance',
  'verification',
  'departments',
  'sites',
  'categories',
  'cost-centers',
  'company',
  'users-access',
] as const;

const loadRegistryComponent = () =>
  import('../../components/registry/registry.component').then((m) => m.RegistryComponent);

export const REGISTRY_ROUTES: Routes = [
  {
    path: '',
    pathMatch: 'full',
    loadComponent: loadRegistryComponent,
    data: { view: 'dashboard' as ViewName },
  },
  ...REGISTRY_FEATURE_VIEWS.map((view) => ({
    path: view,
    loadComponent: loadRegistryComponent,
    data: { view },
  })),
];
