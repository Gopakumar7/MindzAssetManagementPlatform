import { HttpErrorResponse } from '@angular/common/http';
import { ChangeDetectionStrategy, ChangeDetectorRef, Component } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';

import { AuthService } from '../../services/auth.service';

@Component({
  selector: 'app-forgot-password',
  imports: [FormsModule, RouterLink],
  template: `
    <main class="auth-page">
      <section class="auth-card">
        <p class="eyebrow">MindZen · ALCM / ITAM</p>
        <h1>Reset password</h1>
        <p class="muted">Enter your account email to request a single-use password reset link.</p>
        @if (message) {
          <div class="notice success" role="status">{{ message }}</div>
        }
        @if (errorMessage) {
          <div class="notice error" role="alert">{{ errorMessage }}</div>
        }
        @if (!submitted) {
          <form class="form-grid" (ngSubmit)="submit()">
            <label>Email address<input type="email" name="email" [(ngModel)]="email" required autocomplete="username"></label>
            <button class="primary" type="submit" [disabled]="submitting || !email.trim()">Send reset instructions</button>
          </form>
        }
        <p class="muted">Already have a reset token? <a routerLink="/reset-password">Enter it here</a>.</p>
        <a routerLink="/login">Back to sign in</a>
      </section>
    </main>
  `,
  styles: [`
    .auth-page { min-height: 70vh; display: grid; place-items: center; padding: 2rem 1rem; }
    .auth-card { width: min(100%, 28rem); display: grid; gap: 1rem; padding: 2rem; border: 1px solid #dbe3ee; border-radius: 1rem; background: white; box-shadow: 0 1rem 2.5rem #172b4d12; }
    .auth-card h1, .auth-card p { margin: 0; }
    .auth-card .form-grid { display: grid; gap: 1rem; }
    .auth-card label { display: grid; gap: .35rem; }
    .auth-card input { padding: .7rem; border: 1px solid #cbd5e1; border-radius: .45rem; }
  `],
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class ForgotPasswordComponent {
  email = '';
  message = '';
  errorMessage = '';
  submitted = false;
  submitting = false;

  constructor(
    private readonly auth: AuthService,
    private readonly cdr: ChangeDetectorRef
  ) {}

  submit(): void {
    this.submitting = true;
    this.errorMessage = '';
    this.cdr.markForCheck();
    this.auth.requestPasswordReset(this.email.trim()).subscribe({
      next: (res) => {
        this.submitting = false;
        this.submitted = true;
        this.message =
          res?.message ||
          'If an active account exists for that email, password reset instructions have been issued.';
        this.cdr.markForCheck();
      },
      error: (error: unknown) => {
        this.submitting = false;
        this.errorMessage =
          error instanceof HttpErrorResponse && error.status === 429
            ? 'Too many requests. Please wait before trying again.'
            : 'Unable to submit the password reset request right now. Please try again.';
        this.cdr.markForCheck();
      },
    });
  }
}
