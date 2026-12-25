import { TestBed } from '@angular/core/testing';
import { of, throwError } from 'rxjs';

import {
  RegistryService,
  VerificationExpectedAsset,
  VerificationObservation,
} from '../../../services/registry.service';
import {
  MobileVerificationScannerComponent,
  extractAssetNumberFromScan,
} from './mobile-scanner.component';

describe('MobileVerificationScannerComponent', () => {
  let registrySpy: jasmine.SpyObj<RegistryService>;

  const expectedAssets: VerificationExpectedAsset[] = [
    {
      id: 'exp-1',
      company_id: 'co-1',
      campaign_id: 'camp-1',
      asset_id: 'asset-1',
      asset_number: 'AST-000101',
      model: 'ThinkPad X1',
      is_verified: false,
      expected_site_id: 'site-1',
      expected_location_id: 'loc-1',
    } as VerificationExpectedAsset,
    {
      id: 'exp-2',
      company_id: 'co-1',
      campaign_id: 'camp-1',
      asset_id: 'asset-2',
      asset_number: 'AST-000102',
      model: 'Dell Monitor',
      is_verified: true,
    } as VerificationExpectedAsset,
  ];

  beforeEach(() => {
    registrySpy = jasmine.createSpyObj<RegistryService>('RegistryService', [
      'recordVerificationObservation',
    ]);
    TestBed.configureTestingModule({
      imports: [MobileVerificationScannerComponent],
      providers: [{ provide: RegistryService, useValue: registrySpy }],
    });
  });

  it('extracts asset numbers from MindZen QR lookup URLs and raw CODE128 barcodes', () => {
    expect(extractAssetNumberFromScan('https://alcm.sme.example/?lookup=AST-000101')).toBe('AST-000101');
    expect(extractAssetNumberFromScan('/?lookup=LAP-0042')).toBe('LAP-0042');
    expect(extractAssetNumberFromScan('AST-000101')).toBe('AST-000101');
    expect(extractAssetNumberFromScan('   ')).toBe('');
  });

  it('records observation on valid scan, blocks duplicates, flags invalid labels, and handles network errors', () => {
    const fixture = TestBed.createComponent(MobileVerificationScannerComponent);
    const comp = fixture.componentInstance;
    comp.companyId = 'co-1';
    comp.campaignId = 'camp-1';
    comp.expectedAssets = expectedAssets;
    fixture.detectChanges();

    // Invalid label
    comp.handleScannedValue('UNKNOWN-999');
    expect(comp.feedback?.type).toBe('invalid');
    expect(registrySpy.recordVerificationObservation).not.toHaveBeenCalled();

    // Already verified duplicate scan
    comp.handleScannedValue('AST-000102');
    expect(comp.feedback?.type).toBe('duplicate');
    expect(registrySpy.recordVerificationObservation).not.toHaveBeenCalled();

    // Network error handled cleanly
    registrySpy.recordVerificationObservation.and.returnValue(
      throwError(() => ({ status: 503 }))
    );
    comp.handleScannedValue('https://alcm.sme.example/?lookup=AST-000101');
    expect(comp.feedback?.type).toBe('error');

    // Successful QR URL scan
    registrySpy.recordVerificationObservation.and.returnValue(of({} as VerificationObservation));
    const verifiedSpy = jasmine.createSpy('verified');
    comp.verified.subscribe(verifiedSpy);
    comp.handleScannedValue('https://alcm.sme.example/?lookup=AST-000101');
    expect(comp.feedback?.type).toBe('success');
    expect(verifiedSpy).toHaveBeenCalledWith('exp-1');

    // Immediate re-scan in same session flagged as duplicate
    comp.handleScannedValue('AST-000101');
    expect(comp.feedback?.type).toBe('duplicate');
  });
});
