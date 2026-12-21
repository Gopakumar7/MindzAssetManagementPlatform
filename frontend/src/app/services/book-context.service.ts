import { Injectable, computed, signal } from '@angular/core';
import { Observable, of } from 'rxjs';
import { catchError, tap } from 'rxjs/operators';

import { AssetBook, RegistryService } from './registry.service';

export type BookContextStatus =
  | 'idle'
  | 'loading'
  | 'ready'
  | 'empty'
  | 'revoked'
  | 'error';

/**
 * Authoritative client-side holder for the explicitly selected AssetBook context.
 *
 * Security & correctness invariants (S1-CP4):
 * - NEVER silently defaults to or auto-selects the primary accounting book.
 * - Always validates that the selected book belongs to the active company.
 * - Clears selection immediately when switching companies, logging out, or when
 *   previously selected book access is revoked by the backend.
 * - Does not make authorization decisions; the backend remains authoritative.
 */
@Injectable({ providedIn: 'root' })
export class BookContextService {
  private readonly _companyId = signal<string>('');
  private readonly _books = signal<AssetBook[]>([]);
  private readonly _selectedBookId = signal<string | null>(null);
  private readonly _status = signal<BookContextStatus>('idle');
  private readonly _errorMessage = signal<string>('');
  private loadSeq = 0;

  readonly companyId = this._companyId.asReadonly();
  readonly books = this._books.asReadonly();
  readonly selectedBookId = this._selectedBookId.asReadonly();
  readonly status = this._status.asReadonly();
  readonly errorMessage = this._errorMessage.asReadonly();

  readonly selectedBook = computed<AssetBook | null>(() => {
    const cid = this._companyId();
    const bid = this._selectedBookId();
    if (!cid || !bid) return null;
    const match = this._books().find((b) => b.id === bid && b.company_id === cid);
    return match ?? null;
  });

  readonly hasValidBookSelection = computed<boolean>(() => this.selectedBook() !== null);

  constructor(private readonly registry: RegistryService) {}

  /** Reset all book state (e.g. on company change or logout). */
  reset(): void {
    this.loadSeq++;
    this._companyId.set('');
    this._books.set([]);
    this._selectedBookId.set(null);
    this._status.set('idle');
    this._errorMessage.set('');
  }

  /**
   * Load authorized books for `companyId`.
   * Never auto-selects a book (including primary books).
   * If a book was already explicitly selected for the same company, verifies it is
   * still present and authorized; if removed, marks status as `revoked` and clears selection.
   */
  loadBooksForCompany(companyId: string): Observable<AssetBook[]> {
    const previousCompanyId = this._companyId();
    const previousBookId = previousCompanyId === companyId ? this._selectedBookId() : null;

    if (previousCompanyId !== companyId) {
      this._selectedBookId.set(null);
      this._books.set([]);
    }
    this._companyId.set(companyId);
    this._errorMessage.set('');

    if (!companyId) {
      this._status.set('idle');
      return of([]);
    }

    const reqSeq = ++this.loadSeq;
    this._status.set('loading');

    return this.registry.listAssetBooks(companyId).pipe(
      tap((books) => {
        if (reqSeq !== this.loadSeq || this._companyId() !== companyId) {
          return;
        }
        const companyBooks = books.filter((b) => b.company_id === companyId);
        this._books.set(companyBooks);

        if (previousBookId) {
          const stillAuthorized = companyBooks.some((b) => b.id === previousBookId);
          if (!stillAuthorized) {
            this._selectedBookId.set(null);
            this._status.set('revoked');
            this._errorMessage.set(
              'Access to the previously selected accounting book was revoked or is no longer available. Select an authorized accounting book.'
            );
            return;
          }
        }

        this._status.set(companyBooks.length > 0 ? 'ready' : 'empty');
      }),
      catchError((err: { status?: number; error?: { detail?: string } }) => {
        if (reqSeq !== this.loadSeq || this._companyId() !== companyId) {
          return of([]);
        }
        this._books.set([]);
        this._selectedBookId.set(null);
        if (err?.status === 403) {
          this._status.set('revoked');
          this._errorMessage.set(
            err?.error?.detail || 'You do not have permission to view accounting books for this company.'
          );
        } else {
          this._status.set('error');
          this._errorMessage.set(
            err?.error?.detail || 'Unable to load accounting books for the active company.'
          );
        }
        return of([]);
      })
    );
  }

  /**
   * Explicitly select an accounting book for the active company.
   * Rejects empty values (clears selection) or books not belonging to the active company.
   */
  selectBook(bookId: string | null): boolean {
    if (!bookId) {
      this._selectedBookId.set(null);
      if (this._status() === 'revoked') {
        this._status.set(this._books().length > 0 ? 'ready' : 'empty');
        this._errorMessage.set('');
      }
      return false;
    }
    const cid = this._companyId();
    const match = this._books().find((b) => b.id === bookId && b.company_id === cid);
    if (!match) {
      this._selectedBookId.set(null);
      this._errorMessage.set('Selected accounting book does not belong to the active company.');
      return false;
    }
    this._selectedBookId.set(match.id);
    this._status.set('ready');
    this._errorMessage.set('');
    return true;
  }

  /** Mark the currently selected book as revoked/inaccessible following a backend 403 or 404 mismatch. */
  handleBookAccessError(statusCode: number | undefined, detail?: string): void {
    if (statusCode === 403) {
      this._selectedBookId.set(null);
      this._status.set('revoked');
      this._errorMessage.set(
        detail || 'Access to the selected accounting book was denied or revoked.'
      );
    } else if (statusCode === 404) {
      this._selectedBookId.set(null);
      this._status.set('error');
      this._errorMessage.set(
        detail || 'The selected accounting book was not found in the active company. Please re-select a book.'
      );
    }
  }

  /**
   * Returns the validated explicit bookId for `companyId`, or `null` if no valid book
   * belonging to `companyId` is explicitly selected.
   */
  resolveExplicitBookId(companyId: string): string | null {
    if (!companyId || this._companyId() !== companyId) {
      return null;
    }
    const book = this.selectedBook();
    if (!book || book.company_id !== companyId) {
      return null;
    }
    return book.id;
  }
}
