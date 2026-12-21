import { TestBed } from '@angular/core/testing';
import { of, throwError } from 'rxjs';

import { BookContextService } from './book-context.service';
import { AssetBook, RegistryService } from './registry.service';

describe('BookContextService — Explicit AssetBook Context (S1-CP4)', () => {
  let service: BookContextService;
  let registrySpy: jasmine.SpyObj<RegistryService>;

  const makeBook = (id: string, companyId: string, code: string, isPrimary: boolean): AssetBook => ({
    id,
    company_id: companyId,
    book_code: code,
    name: `${code.toUpperCase()} Book`,
    book_type: isPrimary ? 'statutory' : 'group_reporting',
    accounting_framework: isPrimary ? 'INDIAN_AS' : 'IFRS',
    currency: isPrimary ? 'INR' : 'USD',
    fiscal_year_start_month: isPrimary ? 4 : 1,
    proration_mode: 'full_month',
    is_primary: isPrimary,
    status: 'active',
    effective_from: '2026-01-01',
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z'
  });

  beforeEach(() => {
    registrySpy = jasmine.createSpyObj<RegistryService>('RegistryService', ['listAssetBooks']);
    TestBed.configureTestingModule({
      providers: [BookContextService, { provide: RegistryService, useValue: registrySpy }]
    });
    service = TestBed.inject(BookContextService);
  });

  it('never auto-selects the primary book when loading company books', () => {
    const primary = makeBook('b-prim', 'c-1', 'statutory', true);
    const secondary = makeBook('b-ifrs', 'c-1', 'group_ifrs', false);
    registrySpy.listAssetBooks.and.returnValue(of([primary, secondary]));

    service.loadBooksForCompany('c-1').subscribe();

    expect(service.books().length).toBe(2);
    expect(service.selectedBookId()).toBeNull();
    expect(service.selectedBook()).toBeNull();
    expect(service.resolveExplicitBookId('c-1')).toBeNull();
    expect(service.status()).toBe('ready');
  });

  it('supports explicit selection, book switching, and rejects cross-company book IDs', () => {
    const primary = makeBook('b-prim', 'c-1', 'statutory', true);
    const secondary = makeBook('b-ifrs', 'c-1', 'group_ifrs', false);
    registrySpy.listAssetBooks.and.returnValue(of([primary, secondary]));
    service.loadBooksForCompany('c-1').subscribe();

    expect(service.selectBook('b-ifrs')).toBeTrue();
    expect(service.resolveExplicitBookId('c-1')).toBe('b-ifrs');
    expect(service.resolveExplicitBookId('c-other')).toBeNull();

    expect(service.selectBook('b-prim')).toBeTrue();
    expect(service.resolveExplicitBookId('c-1')).toBe('b-prim');

    expect(service.selectBook('b-from-other-company')).toBeFalse();
    expect(service.selectedBookId()).toBeNull();
    expect(service.errorMessage()).toContain('does not belong');
  });

  it('clears selected book immediately when switching companies', () => {
    const c1Book = makeBook('b-c1', 'c-1', 'statutory', true);
    const c2Book = makeBook('b-c2', 'c-2', 'statutory', true);
    registrySpy.listAssetBooks.and.returnValues(of([c1Book]), of([c2Book]));

    service.loadBooksForCompany('c-1').subscribe();
    service.selectBook('b-c1');
    expect(service.resolveExplicitBookId('c-1')).toBe('b-c1');

    service.loadBooksForCompany('c-2').subscribe();
    expect(service.selectedBookId()).toBeNull();
    expect(service.resolveExplicitBookId('c-2')).toBeNull();
    expect(service.resolveExplicitBookId('c-1')).toBeNull();
  });

  it('detects revoked access when a previously selected book disappears on reload or returns 403', () => {
    const b1 = makeBook('b-1', 'c-1', 'statutory', true);
    const b2 = makeBook('b-2', 'c-1', 'group_ifrs', false);
    registrySpy.listAssetBooks.and.returnValues(of([b1, b2]), of([b1]));

    service.loadBooksForCompany('c-1').subscribe();
    service.selectBook('b-2');
    expect(service.selectedBookId()).toBe('b-2');

    // Reload for same company without b-2 -> revoked
    service.loadBooksForCompany('c-1').subscribe();
    expect(service.selectedBookId()).toBeNull();
    expect(service.status()).toBe('revoked');
    expect(service.errorMessage()).toContain('revoked');

    // 403 on book load -> revoked
    registrySpy.listAssetBooks.and.returnValue(throwError(() => ({ status: 403, error: { detail: 'Book access denied' } })));
    service.loadBooksForCompany('c-1').subscribe();
    expect(service.status()).toBe('revoked');
    expect(service.errorMessage()).toBe('Book access denied');
  });

  it('handles 403 and 404 book access errors cleanly', () => {
    const b1 = makeBook('b-1', 'c-1', 'statutory', true);
    registrySpy.listAssetBooks.and.returnValue(of([b1]));
    service.loadBooksForCompany('c-1').subscribe();
    service.selectBook('b-1');

    service.handleBookAccessError(403, 'Access restricted to authorised accounting book scope');
    expect(service.selectedBookId()).toBeNull();
    expect(service.selectedBook()).toBeNull();
    expect(service.resolveExplicitBookId('c-1')).toBeNull();
    expect(service.status()).toBe('revoked');
    expect(service.errorMessage()).toContain('authorised accounting book scope');

    service.selectBook('b-1');
    service.handleBookAccessError(404, 'Accounting book not found in this company');
    expect(service.selectedBookId()).toBeNull();
    expect(service.status()).toBe('error');
  });
});
