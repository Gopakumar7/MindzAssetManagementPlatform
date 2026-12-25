import { ChangeDetectionStrategy, Component, inject } from '@angular/core';
import { Router, RouterLink, RouterOutlet } from '@angular/router';

import { AuthService } from './services/auth.service';
import { BookContextService } from './services/book-context.service';

@Component({
  selector: 'app-root',
  imports: [RouterLink, RouterOutlet],
  template: `
    <header class="global-header">
      <a class="brand" routerLink="/">MindZen ALCM / ITAM</a>
      <nav aria-label="Application">
        @if (auth.currentUser(); as user) {
          <a routerLink="/">Assets</a>
          <a routerLink="/finance">Finance</a>
        }
        <a routerLink="/status">Status</a>
        @if (auth.currentUser(); as user) {
          <span class="nav-user-email" [title]="user.email">{{ user.email }}</span>
          <button type="button" class="nav-signout" (click)="logout()">Sign out</button>
        } @else {
          <a routerLink="/login">Sign in</a>
        }
      </nav>
    </header>
    <router-outlet />
  `,
  styles: [`
    .global-header { min-height: 3.75rem; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 0.5rem 1rem; padding: 0.5rem 1.5rem; border-bottom: 1px solid #e2e8f0; background: #fff; max-width: 100%; }
    .global-header nav { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem 1rem; min-width: 0; max-width: 100%; }
    .global-header a { color: #24446b; text-decoration: none; font-weight: 600; }
    .global-header button { border: 0; background: transparent; color: #24446b; cursor: pointer; font: inherit; font-weight: 600; }
    .brand { letter-spacing: .02em; white-space: nowrap; }
    .nav-user-email { color: #334155; font-size: 0.9rem; max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    @media (max-width: 640px) {
      .global-header { padding: 0.5rem 0.75rem; align-items: flex-start; }
      .global-header nav { width: 100%; gap: 0.35rem 0.75rem; }
      .global-header nav a, .global-header nav button { min-height: 44px; display: inline-flex; align-items: center; padding: 0.25rem 0.2rem; }
      .nav-user-email { max-width: 100%; font-size: 0.82rem; flex: 1 1 100%; }
    }
  `],
  changeDetection: ChangeDetectionStrategy.Eager
})
export class AppComponent {
  private readonly bookContext = inject(BookContextService);

  constructor(readonly auth: AuthService, private readonly router: Router) {}

  logout(): void {
    this.bookContext.reset();
    this.auth.logout().subscribe({
      next: () => void this.router.navigate(['/login']),
      error: () => void this.router.navigate(['/login'])
    });
  }
}
