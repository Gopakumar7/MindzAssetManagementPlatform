import { HttpErrorResponse } from '@angular/common/http';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { of, Subject, throwError } from 'rxjs';

import { AssetTransfer, AssetTransferService } from '../../services/asset-transfer.service';
import { Asset, MasterRecord, RegistryService } from '../../services/registry.service';
import { AssetTransferFormModalComponent } from './asset-transfer-form-modal.component';

describe('AssetTransferFormModalComponent', () => {
  let component: AssetTransferFormModalComponent;
  let fixture: ComponentFixture<AssetTransferFormModalComponent>;
  let transferService: jasmine.SpyObj<AssetTransferService>;
  let registryService: jasmine.SpyObj<RegistryService>;

  const assets: Asset[] = [
    {
      id: 'ast-stock',
      company_id: 'comp-1',
      category_id: 'cat-1',
      asset_number: 'AST-001',
      serial_number: 'SN1',
      manufacturer: 'Dell',
      model: 'Latitude',
      acquisition_date: null,
      acquisition_cost: null,
      status: 'in_stock',
      site_id: 'site-1',
      location_id: 'loc-1',
      responsible_department_id: 'dept-1',
      cost_center_id: 'cc-1',
      custodian_name: null,
      vendor_reference: null,
      invoice_reference: null,
      warranty_start: null,
      warranty_end: null,
      notes: null,
    },
    {
      id: 'ast-transit',
      company_id: 'comp-1',
      category_id: 'cat-1',
      asset_number: 'AST-002',
      serial_number: 'SN2',
      manufacturer: 'Dell',
      model: 'XPS',
      acquisition_date: null,
      acquisition_cost: null,
      status: 'in_transit',
      site_id: 'site-1',
      location_id: 'loc-1',
      responsible_department_id: 'dept-1',
      cost_center_id: 'cc-1',
      custodian_name: null,
      vendor_reference: null,
      invoice_reference: null,
      warranty_start: null,
      warranty_end: null,
      notes: null,
    },
  ];

  const sites: MasterRecord[] = [
    { id: 'site-1', company_id: 'comp-1', code: 'HQ', name: 'Headquarters', is_active: true },
    { id: 'site-2', company_id: 'comp-1', code: 'BR', name: 'Branch', is_active: true },
  ];

  const locations: MasterRecord[] = [
    { id: 'loc-1', company_id: 'comp-1', site_id: 'site-1', code: 'L1', name: 'Floor 1', is_active: true },
    { id: 'loc-1b', company_id: 'comp-1', site_id: 'site-1', code: 'L2', name: 'Floor 2', is_active: true },
    { id: 'loc-2', company_id: 'comp-1', site_id: 'site-2', code: 'BL1', name: 'Branch L1', is_active: true },
  ];

  const createdTransfer = { id: 'trf-1', transfer_number: 'CO-TRF-001', status: 'draft' } as AssetTransfer;

  beforeEach(async () => {
    transferService = jasmine.createSpyObj('AssetTransferService', [
      'createTransfer',
      'updateTransfer',
      'submitTransfer',
    ]);
    registryService = jasmine.createSpyObj('RegistryService', ['listLocations']);
    transferService.createTransfer.and.returnValue(of(createdTransfer));
    transferService.submitTransfer.and.returnValue(of({ ...createdTransfer, status: 'pending_approval' }));
    transferService.updateTransfer.and.returnValue(of(createdTransfer));

    await TestBed.configureTestingModule({
      imports: [AssetTransferFormModalComponent],
      providers: [
        { provide: AssetTransferService, useValue: transferService },
        { provide: RegistryService, useValue: registryService },
      ],
    }).compileComponents();

    fixture = TestBed.createComponent(AssetTransferFormModalComponent);
    component = fixture.componentInstance;
    component.companyId = 'comp-1';
    component.assets = assets;
    component.sites = sites;
    component.allLocations = locations;
    fixture.detectChanges();
  });

  it('excludes ineligible assets (in_transit, maintenance, etc.)', () => {
    expect(component.eligibleAssets.map((a) => a.id)).toEqual(['ast-stock']);
    expect(component.ineligibleAssetCount).toBe(1);
  });

  it('validates inter_site cannot target the same site', () => {
    component.assetId = 'ast-stock';
    component.transferType = 'inter_site';
    component.onSiteChange('site-1');
    component.destinationLocationId = 'loc-1b';
    component.reason = 'Move';

    expect(component.validationError).toContain('different from the current asset site');
    expect(component.canSubmitForm).toBeFalse();
  });

  it('validates relocation cannot target the same site and location', () => {
    component.assetId = 'ast-stock';
    component.transferType = 'relocation';
    component.onSiteChange('site-1');
    component.destinationLocationId = 'loc-1';
    component.reason = 'Move';

    expect(component.validationError).toContain('different from the current asset location');
  });

  it('creates a draft transfer when Save as Draft is clicked', () => {
    spyOn(component.saved, 'emit');
    component.assetId = 'ast-stock';
    component.transferType = 'inter_site';
    component.onSiteChange('site-2');
    component.destinationLocationId = 'loc-2';
    component.reason = 'New office';

    component.saveDraft();

    expect(transferService.createTransfer).toHaveBeenCalledWith('comp-1', {
      asset_id: 'ast-stock',
      transfer_type: 'inter_site',
      destination_site_id: 'site-2',
      destination_location_id: 'loc-2',
      destination_department_id: null,
      destination_cost_center_id: null,
      reason: 'New office',
    });
    expect(transferService.submitTransfer).not.toHaveBeenCalled();
    expect(component.saved.emit).toHaveBeenCalledWith({ transfer: createdTransfer, submitted: false });
  });

  it('chains create and submit when Save & Submit for Approval is clicked', () => {
    spyOn(component.saved, 'emit');
    component.assetId = 'ast-stock';
    component.transferType = 'inter_site';
    component.onSiteChange('site-2');
    component.destinationLocationId = 'loc-2';
    component.reason = 'Urgent move';

    component.saveAndSubmit();

    expect(transferService.createTransfer).toHaveBeenCalled();
    expect(transferService.submitTransfer).toHaveBeenCalledWith('comp-1', 'trf-1', {});
    expect(component.saved.emit).toHaveBeenCalledWith({
      transfer: jasmine.objectContaining({ status: 'pending_approval' }),
      submitted: true,
    });
  });

  it('prevents duplicate submissions while request is in flight', () => {
    const pending$ = new Subject<AssetTransfer>();
    transferService.createTransfer.and.returnValue(pending$.asObservable());

    component.assetId = 'ast-stock';
    component.transferType = 'inter_site';
    component.onSiteChange('site-2');
    component.destinationLocationId = 'loc-2';
    component.reason = 'Move';

    component.saveDraft();
    component.saveDraft();

    expect(transferService.createTransfer).toHaveBeenCalledTimes(1);
    pending$.complete();
  });

  it('handles 409 conflict gracefully without leaking stack traces', () => {
    transferService.createTransfer.and.returnValue(
      throwError(() => new HttpErrorResponse({ status: 409, error: { detail: 'Active transfer already exists' } }))
    );
    component.assetId = 'ast-stock';
    component.transferType = 'inter_site';
    component.onSiteChange('site-2');
    component.destinationLocationId = 'loc-2';
    component.reason = 'Duplicate';

    component.saveDraft();
    expect(component.error).toBe('Active transfer already exists');
    expect(component.submitting).toBeFalse();
  });

  it('transitions to edit mode on Save & Submit partial failure and retries submit without recreating draft', () => {
    const persistedDraft: AssetTransfer = {
      ...createdTransfer,
      id: 'trf-persisted-1',
      transfer_number: 'CO-TRF-2026-27-00099',
      status: 'draft',
      asset_id: 'ast-stock',
      transfer_type: 'inter_site',
      source_site_id: 'site-1',
      source_location_id: 'loc-1',
      source_department_id: 'dept-1',
      source_cost_center_id: 'cc-1',
      source_status: 'in_stock',
      destination_site_id: 'site-2',
      destination_location_id: 'loc-2',
      reason: 'Move',
    };
    transferService.createTransfer.and.returnValue(of(persistedDraft));
    transferService.submitTransfer.and.returnValue(
      throwError(() => new HttpErrorResponse({ status: 500, error: 'Transient error' }))
    );

    spyOn(component.saved, 'emit');
    spyOn(component.draftPersisted, 'emit');

    component.assetId = 'ast-stock';
    component.transferType = 'inter_site';
    component.onSiteChange('site-2');
    component.destinationLocationId = 'loc-2';
    component.reason = 'Move';

    // Step 1: create succeeds, submit fails
    component.saveAndSubmit();

    expect(transferService.createTransfer).toHaveBeenCalledTimes(1);
    expect(transferService.submitTransfer).toHaveBeenCalledWith('comp-1', 'trf-persisted-1', {});
    expect(component.draftPersisted.emit).toHaveBeenCalledWith(persistedDraft);
    expect(component.editingTransfer?.id).toBe('trf-persisted-1');
    expect(component.isEditMode).toBeTrue();
    expect(component.createdDraftInSession).toBeTrue();
    expect(component.partialDraftNotice).toContain('CO-TRF-2026-27-00099');
    expect(component.saved.emit).not.toHaveBeenCalled();

    // Step 2: retry submit — must NOT recreate draft and must prevent duplicate concurrent calls
    const retry$ = new Subject<AssetTransfer>();
    transferService.submitTransfer.and.returnValue(retry$.asObservable());

    component.saveAndSubmit();
    component.saveAndSubmit(); // duplicate click ignored while submitting

    expect(transferService.createTransfer).toHaveBeenCalledTimes(1);
    expect(transferService.submitTransfer).toHaveBeenCalledTimes(2);
    expect(transferService.submitTransfer).toHaveBeenCalledWith('comp-1', 'trf-persisted-1', {});

    const submitted = { ...persistedDraft, status: 'pending_approval' as const };
    retry$.next(submitted);
    retry$.complete();

    expect(component.saved.emit).toHaveBeenCalledWith({ transfer: submitted, submitted: true });
    expect(component.partialDraftNotice).toBeNull();
  });

  it('ignores stale Site A location response when Site B is selected rapidly', () => {
    component.allLocations = []; // force API fetch
    const siteA$ = new Subject<MasterRecord[]>();
    const siteB$ = new Subject<MasterRecord[]>();
    registryService.listLocations.and.callFake((_cid, sid) => (sid === 'site-1' ? siteA$ : siteB$));

    component.onSiteChange('site-1');
    component.onSiteChange('site-2');

    const siteBLocs: MasterRecord[] = [
      { id: 'loc-b1', company_id: 'comp-1', site_id: 'site-2', code: 'BL1', name: 'Branch L1', is_active: true },
    ];
    const siteALocs: MasterRecord[] = [
      { id: 'loc-a1', company_id: 'comp-1', site_id: 'site-1', code: 'AL1', name: 'HQ L1', is_active: true },
    ];

    // Site B resolves first, then stale Site A resolves later
    siteB$.next(siteBLocs);
    siteB$.complete();
    siteA$.next(siteALocs);
    siteA$.complete();

    expect(component.destinationSiteId).toBe('site-2');
    expect(component.siteLocations).toEqual(siteBLocs);
  });

  it('displays truncation notice when assetPoolTotal exceeds loaded assets', () => {
    component.assetPoolTotal = 150;
    fixture.detectChanges();
    const notice = fixture.nativeElement.querySelector('#asset-limit-notice');
    expect(notice).not.toBeNull();
    expect(notice.textContent).toContain('150');
  });
});
