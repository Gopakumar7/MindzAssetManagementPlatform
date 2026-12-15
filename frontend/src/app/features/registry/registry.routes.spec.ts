import { routes } from '../../app.routes';
import { authenticatedGuard } from '../../auth/auth.guard';
import { REGISTRY_FEATURE_VIEWS, REGISTRY_ROUTES } from './registry.routes';

describe('Milestone 1A.1 Lazy-Loaded Registry Feature Routes', () => {
  it('protects the lazy-loaded registry feature boundary with authenticatedGuard', () => {
    const rootFeatureRoute = routes.find((r) => r.path === '');
    expect(rootFeatureRoute).toBeDefined();
    expect(rootFeatureRoute?.canActivate).toContain(authenticatedGuard);
    expect(typeof rootFeatureRoute?.loadChildren).toBe('function');
  });

  it('keeps public auth and status routes lazy-loaded without authenticatedGuard', () => {
    for (const publicPath of ['login', 'invite', 'status']) {
      const route = routes.find((r) => r.path === publicPath);
      expect(route).toBeDefined();
      expect(typeof route?.loadComponent).toBe('function');
      expect(route?.canActivate).toBeUndefined();
    }
  });

  it('preserves root path and exposes explicit lazy feature routes for every registry domain', () => {
    const defaultRoute = REGISTRY_ROUTES.find((r) => r.path === '');
    expect(defaultRoute).toBeDefined();
    expect(defaultRoute?.pathMatch).toBe('full');
    expect(typeof defaultRoute?.loadComponent).toBe('function');

    for (const view of REGISTRY_FEATURE_VIEWS) {
      const featureRoute = REGISTRY_ROUTES.find((r) => r.path === view);
      expect(featureRoute).withContext(`Missing route for view "${view}"`).toBeDefined();
      expect(featureRoute?.data?.['view']).toBe(view);
      expect(typeof featureRoute?.loadComponent).toBe('function');
    }
  });

  it('preserves wildcard fallback redirect to root', () => {
    const wildcard = routes.find((r) => r.path === '**');
    expect(wildcard?.redirectTo).toBe('');
  });
});
