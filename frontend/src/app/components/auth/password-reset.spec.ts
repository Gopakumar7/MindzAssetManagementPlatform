import { HttpErrorResponse } from '@angular/common/http';
import { TestBed } from '@angular/core/testing';
import { ActivatedRoute, provideRouter } from '@angular/router';
import { of, throwError } from 'rxjs';

import { AuthService } from '../../services/auth.service';
import { ForgotPasswordComponent } from './forgot-password.component';
import { ResetPasswordComponent } from './reset-password.component';

describe('Stage 4A Password Reset Components', () => {
  let authSpy: jasmine.SpyObj<AuthService>;

  beforeEach(() => {
    authSpy = jasmine.createSpyObj<AuthService>('AuthService', [
      'requestPasswordReset',
      'confirmPasswordReset',
    ]);
  });

  it('ForgotPasswordComponent submits email and displays generic non-enumerating confirmation', () => {
    authSpy.requestPasswordReset.and.returnValue(
      of({
        status: 'accepted',
        message: 'If an active account exists for that email, password reset instructions have been issued.',
      })
    );
    TestBed.configureTestingModule({
      imports: [ForgotPasswordComponent],
      providers: [provideRouter([]), { provide: AuthService, useValue: authSpy }],
    });
    const fixture = TestBed.createComponent(ForgotPasswordComponent);
    const comp = fixture.componentInstance;
    comp.email = 'user@sme.example';
    comp.submit();
    fixture.detectChanges();

    expect(authSpy.requestPasswordReset).toHaveBeenCalledWith('user@sme.example');
    expect(comp.submitted).toBeTrue();
    expect(fixture.nativeElement.textContent).toContain('If an active account exists');
  });

  it('ResetPasswordComponent validates password match, handles 400 error, and completes reset', () => {
    TestBed.configureTestingModule({
      imports: [ResetPasswordComponent],
      providers: [
        provideRouter([]),
        { provide: AuthService, useValue: authSpy },
        {
          provide: ActivatedRoute,
          useValue: { snapshot: { queryParamMap: { get: () => 'tok-12345678901234567890123456789012' } } },
        },
      ],
    });
    const fixture = TestBed.createComponent(ResetPasswordComponent);
    const comp = fixture.componentInstance;
    expect(comp.token).toBe('tok-12345678901234567890123456789012');

    // Mismatch blocked client-side
    comp.password = 'StrongPassword!123';
    comp.confirmPassword = 'DifferentPassword!123';
    comp.submit();
    expect(authSpy.confirmPasswordReset).not.toHaveBeenCalled();
    expect(comp.errorMessage).toContain('do not match');

    // Expired/invalid token 400 surfaced cleanly
    authSpy.confirmPasswordReset.and.returnValue(
      throwError(() => new HttpErrorResponse({ status: 400 }))
    );
    comp.confirmPassword = 'StrongPassword!123';
    comp.submit();
    expect(comp.errorMessage).toContain('invalid, expired, or has already been used');

    // Valid token succeeds
    authSpy.confirmPasswordReset.and.returnValue(of({ status: 'password_reset' }));
    comp.submit();
    fixture.detectChanges();
    expect(comp.completed).toBeTrue();
    expect(fixture.nativeElement.textContent).toContain('password has been updated');
  });
});
