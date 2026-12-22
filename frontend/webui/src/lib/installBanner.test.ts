import { currentVisit, installBannerEligible, noteFinishedReply } from './installBanner';

// A new visit is a new browser session: sessionStorage starts empty again while
// localStorage keeps what the earlier visit wrote.
const newVisit = () => sessionStorage.clear();

describe('install banner eligibility', () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
  });

  it('is off on a first visit, even after a finished reply', () => {
    expect(installBannerEligible()).toBe(false);
    noteFinishedReply();
    expect(installBannerEligible()).toBe(false);
  });

  it('is on from the visit after the first finished reply', () => {
    noteFinishedReply();
    newVisit();
    expect(installBannerEligible()).toBe(true);
    newVisit();
    expect(installBannerEligible()).toBe(true);
  });

  it('is off on a later visit when no reply has finished yet', () => {
    newVisit();
    expect(installBannerEligible()).toBe(false);
  });

  it('keeps the visit of the first reply when later replies finish', () => {
    noteFinishedReply();
    newVisit();
    noteFinishedReply();
    expect(installBannerEligible()).toBe(true);
  });

  it('keeps one visit id through a reload of the same session', () => {
    expect(currentVisit()).toBe(currentVisit());
  });
});
