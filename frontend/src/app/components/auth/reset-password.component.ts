import { HttpErrorResponse } from '@angular/common/http';
import { ChangeDetectionStrategy, ChangeDetectorRef, Component } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, RouterLink } from '@angular/router';

import { AuthService } from '../../services/auth.service';

@Component({
  selector: 'app-reset-password',
  imports: [FormsModule, RouterLink],
  template: `
    <main class="auth-page">
      <section class="auth-card">
        <p class="eyebrow">MindZen · ALCM / ITAM</p>
        <h1>Choose a new password</h1>
        <p class="muted">Enter your single-use reset token and choose a new password (12 characters minimum).</p>
        @if (message) {
          <div class="notice success" role="status">{{ message }}</div>
        }
        @if (errorMessage) {
          <div class="notice error" role="alert">{{ errorMessage }}</div>
        }
        @if (!completed) {
          <form class="form-grid" (ngSubmit)="submit()">
            <label>Reset token<input name="token" [(ngModel)]="token" required autocomplete="one-time-code"></label>
            <label>New password (12 characters minimum)<input type="password" name="password" [(ngModel)]="password" required minlength="12" autocomplete="new-password"></label>
            <label>Confirm new password<input type="password" name="confirmPassword" [(ngModel)]="confirmPassword" required minlength="12" autocomplete="new-password"></label>
            <button class="primary" type="submit" [disabled]="submitting || !token.trim() || password.length < 12">Update password</button>
          </form>
        } @else {
          <a routerLink="/login">Continue to sign in</a>
        }
      </section>
    </main>
  `,
  styles: [`
    .auth-page { min-height: 70vh; display: grid; place-items: center; padding: 2rem 1rem; }
    .auth-card { width: min(100%, 30rem); display: grid; gap: 1rem; padding: 2rem; border: 1px solid #dbe3ee; border-radius: 1rem; background: white; }
    .auth-card h1, .auth-card p { margin: 0; }
    .auth-card .form-grid { display: grid; gap: 1rem; }
    .auth-card label { display: grid; gap: .35rem; }
    .auth-card input { padding: .7rem; border: 1px solid #cbd5e1; border-radius: .45rem; }
  `],
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class ResetPasswordComponent {
  token: string;
  password = '';
  confirmPassword = '';
  message = '';
  errorMessage = '';
  completed = false;
  submitting = false;

  constructor(
    route: ActivatedRoute,
    private readonly auth: AuthService,
    private readonly cdr: ChangeDetectorRef
  ) {
    this.token = route.snapshot.queryParamMap.get('token') ?? '';
  }

  submit(): void {
    this.errorMessage = '';
    if (this.password !== this.confirmPassword) {
      this.errorMessage = 'Passwords do not match.';
      this.cdr.markForCheck();
      return;
    }
    this.submitting = true;
    this.cdr.markForCheck();
    this.auth.confirmPasswordReset(this.token.trim(), this.password).subscribe({
      next: () => {
        this.submitting = false;
        this.completed = true;
        this.password = '';
        this.confirmPassword = '';
        this.message = 'Your password has been updated and previous sessions were signed out. You can now sign in.';
        this.cdr.markForCheck();
      },
      error: (error: unknown) => {
        this.submitting = false;
        this.errorMessage =
          error instanceof HttpErrorResponse && error.status === 400
            ? 'This password reset token is invalid, expired, or has already been used.'
            : 'Unable to reset your password right now. Please try again.';
        this.cdr.markForCheck();
      },
    });
  }
}
