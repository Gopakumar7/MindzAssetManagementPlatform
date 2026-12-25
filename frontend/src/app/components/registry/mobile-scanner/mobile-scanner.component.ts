import { CommonModule } from '@angular/common';
import {
  ChangeDetectionStrategy,
  ChangeDetectorRef,
  Component,
  ElementRef,
  EventEmitter,
  Input,
  OnDestroy,
  OnInit,
  Output,
  ViewChild,
} from '@angular/core';
import { FormsModule } from '@angular/forms';

import {
  RegistryService,
  VerificationExpectedAsset,
} from '../../../services/registry.service';

export interface ScanFeedback {
  type: 'success' | 'duplicate' | 'invalid' | 'error';
  message: string;
}

/**
 * Extract an asset number from either a MindZen QR lookup URL (`/?lookup=AST-000123`)
 * or a raw CODE128 / asset tag string (`AST-000123`).
 */
export function extractAssetNumberFromScan(rawValue: string): string {
  const trimmed = (rawValue || '').trim();
  if (!trimmed) {
    return '';
  }
  try {
    const parsed = new URL(trimmed, 'https://mindzen.local');
    const lookup = parsed.searchParams.get('lookup');
    if (lookup && lookup.trim()) {
      return lookup.trim();
    }
  } catch {
    // Fall back to raw trimmed barcode string
  }
  return trimmed;
}

@Component({
  selector: 'app-mobile-verification-scanner',
  standalone: true,
  imports: [CommonModule, FormsModule],
  template: `
    <div class="scanner-backdrop" role="dialog" aria-modal="true" aria-labelledby="scanner-title">
      <div class="scanner-sheet">
        <header class="scanner-header">
          <div>
            <p class="scanner-eyebrow">Physical Verification</p>
            <h3 id="scanner-title">Scan QR / Barcode</h3>
          </div>
          <button type="button" class="scanner-close" (click)="closeScanner()" aria-label="Close scanner">✕</button>
        </header>

        <div class="camera-area">
          @if (cameraState === 'active') {
            <video #videoEl class="camera-video" autoplay playsinline muted></video>
            <p class="camera-hint">Point camera at a MindZen QR or CODE128 asset label.</p>
          } @else if (cameraState === 'denied') {
            <div class="camera-notice" role="status">
              <strong>Camera permission denied.</strong>
              <p>Allow camera access in your browser settings, or enter/scan the asset tag below.</p>
            </div>
          } @else if (cameraState === 'unavailable') {
            <div class="camera-notice" role="status">
              <strong>Camera scanning unavailable on this device or browser.</strong>
              <p>Use a USB/Bluetooth barcode scanner or enter the asset tag below.</p>
            </div>
          } @else {
            <div class="camera-notice" role="status">
              <p>Starting camera…</p>
            </div>
          }
        </div>

        <form class="manual-scan-form" (ngSubmit)="submitManualScan()">
          <label for="scan-tag-input">Asset tag or scanned URL</label>
          <div class="manual-scan-row">
            <input
              id="scan-tag-input"
              name="manualTag"
              [(ngModel)]="manualInput"
              placeholder="e.g. AST-000123"
              autocomplete="off"
              autocapitalize="characters"
            />
            <button type="submit" class="scan-submit" [disabled]="recording || !manualInput.trim()">
              {{ recording ? 'Saving…' : 'Verify' }}
            </button>
          </div>
        </form>

        @if (feedback) {
          <div
            class="scan-feedback"
            [ngClass]="'feedback-' + feedback.type"
            [attr.role]="feedback.type === 'error' || feedback.type === 'invalid' ? 'alert' : 'status'"
            data-testid="scan-feedback"
          >
            {{ feedback.message }}
          </div>
        }

        <footer class="scanner-footer">
          <span>Session verified: <strong>{{ verifiedThisSession.size }}</strong></span>
          <button type="button" class="secondary" (click)="closeScanner()">Done</button>
        </footer>
      </div>
    </div>
  `,
  styles: [`
    .scanner-backdrop { position: fixed; inset: 0; background: rgba(15,23,42,.6); display: grid; place-items: center; padding: .75rem; z-index: 1000; }
    .scanner-sheet { width: min(100%, 30rem); max-height: 92vh; overflow-y: auto; background: #fff; border-radius: 1rem; padding: 1.25rem; display: grid; gap: 1rem; box-shadow: 0 20px 50px rgba(15,23,42,.25); }
    .scanner-header { display: flex; justify-content: space-between; align-items: flex-start; gap: .5rem; }
    .scanner-header h3 { margin: .15rem 0 0; }
    .scanner-eyebrow { margin: 0; font-size: .72rem; text-transform: uppercase; letter-spacing: .08em; color: #475569; }
    .scanner-close { min-width: 44px; min-height: 44px; border: 1px solid #cbd5e1; border-radius: .6rem; background: #f8fafc; font-size: 1.1rem; cursor: pointer; }
    .camera-area { border-radius: .75rem; overflow: hidden; background: #0f172a; color: #fff; }
    .camera-video { width: 100%; max-height: 240px; object-fit: cover; display: block; }
    .camera-hint { margin: 0; padding: .5rem .75rem; font-size: .82rem; background: #1e293b; color: #e2e8f0; }
    .camera-notice { padding: 1rem; background: #f8fafc; color: #334155; border: 1px solid #e2e8f0; border-radius: .75rem; font-size: .88rem; }
    .camera-notice p { margin: .35rem 0 0; }
    .manual-scan-form { display: grid; gap: .4rem; }
    .manual-scan-form label { font-size: .84rem; font-weight: 600; color: #334155; }
    .manual-scan-row { display: flex; gap: .5rem; }
    .manual-scan-row input { flex: 1; min-height: 44px; padding: .5rem .75rem; border: 1px solid #cbd5e1; border-radius: .5rem; font-size: 1rem; }
    .scan-submit { min-height: 44px; padding: 0 1.1rem; border: none; border-radius: .5rem; background: #2563eb; color: #fff; font-weight: 600; cursor: pointer; }
    .scan-submit:disabled { opacity: .55; cursor: not-allowed; }
    .scan-feedback { padding: .75rem .9rem; border-radius: .6rem; font-size: .9rem; font-weight: 500; }
    .feedback-success { background: #dcfce7; color: #166534; }
    .feedback-duplicate { background: #fef3c7; color: #92400e; }
    .feedback-invalid, .feedback-error { background: #fee2e2; color: #991b1b; }
    .scanner-footer { display: flex; justify-content: space-between; align-items: center; padding-top: .5rem; border-top: 1px solid #e2e8f0; }
    .scanner-footer button { min-height: 44px; padding: 0 1rem; }
  `],
  changeDetection: ChangeDetectionStrategy.OnPush,
})
export class MobileVerificationScannerComponent implements OnInit, OnDestroy {
  @Input({ required: true }) companyId!: string;
  @Input({ required: true }) campaignId!: string;
  @Input() expectedAssets: VerificationExpectedAsset[] = [];

  @Output() verified = new EventEmitter<string>();
  @Output() closed = new EventEmitter<void>();

  @ViewChild('videoEl') videoRef?: ElementRef<HTMLVideoElement>;

  cameraState: 'starting' | 'active' | 'denied' | 'unavailable' = 'starting';
  manualInput = '';
  recording = false;
  feedback: ScanFeedback | null = null;
  readonly verifiedThisSession = new Set<string>();

  private mediaStream: MediaStream | null = null;
  private scanTimer: ReturnType<typeof setInterval> | null = null;
  private lastScannedRaw = '';
  private lastScannedAt = 0;

  constructor(
    private readonly registry: RegistryService,
    private readonly cdr: ChangeDetectorRef
  ) {}

  ngOnInit(): void {
    void this.initCamera();
  }

  ngOnDestroy(): void {
    this.stopCamera();
  }

  async initCamera(): Promise<void> {
    if (
      typeof navigator === 'undefined' ||
      !navigator.mediaDevices ||
      typeof navigator.mediaDevices.getUserMedia !== 'function' ||
      typeof (globalThis as Record<string, unknown>)['BarcodeDetector'] === 'undefined'
    ) {
      this.cameraState = 'unavailable';
      this.cdr.markForCheck();
      return;
    }

    try {
      this.mediaStream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: { ideal: 'environment' } },
        audio: false,
      });
      this.cameraState = 'active';
      this.cdr.markForCheck();

      setTimeout(() => {
        const video = this.videoRef?.nativeElement;
        if (video && this.mediaStream) {
          video.srcObject = this.mediaStream;
          this.startBarcodeLoop();
        }
      }, 0);
    } catch (err: unknown) {
      const name = (err as { name?: string })?.name ?? '';
      this.cameraState = name === 'NotAllowedError' || name === 'PermissionDeniedError'
        ? 'denied'
        : 'unavailable';
      this.cdr.markForCheck();
    }
  }

  private startBarcodeLoop(): void {
    const DetectorCtor = (globalThis as Record<string, unknown>)['BarcodeDetector'] as
      | (new (opts: { formats: string[] }) => { detect: (el: HTMLVideoElement) => Promise<Array<{ rawValue: string }>> })
      | undefined;
    if (!DetectorCtor) {
      return;
    }
    const detector = new DetectorCtor({ formats: ['qr_code', 'code_128'] });
    this.scanTimer = setInterval(async () => {
      const video = this.videoRef?.nativeElement;
      if (!video || this.recording || video.readyState < 2) {
        return;
      }
      try {
        const codes = await detector.detect(video);
        if (codes.length > 0 && codes[0].rawValue) {
          const raw = codes[0].rawValue;
          const now = Date.now();
          if (raw === this.lastScannedRaw && now - this.lastScannedAt < 2500) {
            return;
          }
          this.lastScannedRaw = raw;
          this.lastScannedAt = now;
          this.handleScannedValue(raw);
        }
      } catch {
        // Ignore transient frame decode errors
      }
    }, 350);
  }

  submitManualScan(): void {
    const raw = this.manualInput.trim();
    if (!raw) {
      return;
    }
    this.handleScannedValue(raw);
    this.manualInput = '';
    this.cdr.markForCheck();
  }

  handleScannedValue(rawValue: string): void {
    const assetNumber = extractAssetNumberFromScan(rawValue);
    if (!assetNumber) {
      this.feedback = { type: 'invalid', message: 'Invalid label: scanned value was empty.' };
      this.cdr.markForCheck();
      return;
    }

    const match = this.expectedAssets.find(
      (item) => (item.asset_number || '').trim().toLowerCase() === assetNumber.toLowerCase()
    );
    if (!match) {
      this.feedback = {
        type: 'invalid',
        message: `Label "${assetNumber}" is not in this campaign's expected asset list.`,
      };
      this.cdr.markForCheck();
      return;
    }

    if (match.is_verified || this.verifiedThisSession.has(match.id)) {
      this.feedback = {
        type: 'duplicate',
        message: `Duplicate scan: ${match.asset_number} was already verified in this campaign.`,
      };
      this.cdr.markForCheck();
      return;
    }

    this.recording = true;
    this.cdr.markForCheck();
    const todayIso = new Date().toISOString().slice(0, 10);
    this.registry
      .recordVerificationObservation(this.companyId, this.campaignId, match.id, {
        is_found: true,
        observed_condition: 'good',
        actual_location_id: match.expected_location_id ?? null,
        actual_custodian_id: match.expected_custodian_id ?? null,
        verification_date: todayIso,
        remarks: 'Verified via mobile QR/barcode scan',
      })
      .subscribe({
        next: () => {
          this.recording = false;
          this.verifiedThisSession.add(match.id);
          this.feedback = {
            type: 'success',
            message: `Verified ${match.asset_number}${match.model ? ' (' + match.model + ')' : ''}.`,
          };
          this.verified.emit(match.id);
          this.cdr.markForCheck();
        },
        error: () => {
          this.recording = false;
          this.feedback = {
            type: 'error',
            message: `Network or server error recording observation for ${match.asset_number}. Please try again.`,
          };
          this.cdr.markForCheck();
        },
      });
  }

  closeScanner(): void {
    this.stopCamera();
    this.closed.emit();
  }

  private stopCamera(): void {
    if (this.scanTimer !== null) {
      clearInterval(this.scanTimer);
      this.scanTimer = null;
    }
    if (this.mediaStream) {
      this.mediaStream.getTracks().forEach((t) => t.stop());
      this.mediaStream = null;
    }
  }
}
