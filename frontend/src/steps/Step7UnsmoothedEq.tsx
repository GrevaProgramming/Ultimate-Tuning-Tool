import { ChangeEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  api,
  exportEqualizerApoFile,
  LrDipCompensationOffer,
  PairTargetsResponse,
  SnrCheckResult,
  SolveEqResponse,
  SystemHeadroomPlan,
  TracePlotData,
  TuningSession,
} from "../api/client";
import { AcousticChart, AcousticChartPeqOverlay, AcousticChartSeries } from "../components/AcousticChart";
import { AllHiddenChartPlaceholder, ChannelLegendBar } from "../components/ChannelLegendBar";
import { ChannelMutePrompt, isFastModeEnabled, MutePromptTarget } from "../components/ChannelMutePrompt";
import { DetailFlap } from "../components/Disclosure";
import { HeadroomBar } from "../components/HeadroomBar";
import { ManualDspCard, ManualDspChannelTab } from "../components/ManualDspCard";
import { MaxBandsControl } from "../components/MaxBandsControl";
import { StepShell } from "../components/StepShell";
import { VisualGuide } from "../components/VisualGuide";
import { soloChannelInHiddenSet, toggleChannelInHiddenSet } from "../utils/channelVisibility";
import { defaultMaxPeqBandsForSession, getSpeakerColorFamily, OKABE_ITO_COLORS, SpeakerColorFamily } from "../utils/peqCurves";

const COMPARE_PALETTE = OKABE_ITO_COLORS;

interface Props {
  session: TuningSession;
  useMock: boolean;
  onSessionUpdate: (s: TuningSession) => void;
  onNext: () => void;
}

function interpLog(freqs: number[], values: number[], fTarget: number): number {
  if (!freqs.length || !values.length) return 0;
  if (fTarget <= freqs[0]) return values[0];
  const last = freqs.length - 1;
  if (fTarget >= freqs[last]) return values[last];
  const logT = Math.log10(Math.max(1, fTarget));
  let lo = 0;
  let hi = last;
  while (lo + 1 < hi) {
    const mid = (lo + hi) >> 1;
    if (freqs[mid] <= fTarget) lo = mid;
    else hi = mid;
  }
  const f0 = Math.log10(Math.max(1, freqs[lo]));
  const f1 = Math.log10(Math.max(1, freqs[hi]));
  const span = f1 - f0;
  if (span <= 1e-9) return values[lo];
  return values[lo] + ((logT - f0) / span) * (values[hi] - values[lo]);
}

function median(vals: number[]): number {
  if (!vals.length) return 0;
  const s = [...vals].sort((a, b) => a - b);
  const mid = s.length >> 1;
  return s.length % 2 === 0 ? (s[mid - 1] + s[mid]) / 2 : s[mid];
}

function extractAppliedMirrors(session: TuningSession): Record<string, LrDipCompensationOffer> {
  const out: Record<string, LrDipCompensationOffer> = {};
  const resMap = session.lr_dip_resolution_by_pair;
  if (!resMap) return out;
  for (const [pairKey, rec] of Object.entries(resMap)) {
    if (rec?.status === "applied" && rec.offer) {
      out[pairKey] = rec.offer;
    }
  }
  return out;
}

export function Step7UnsmoothedEq({ session, useMock, onSessionUpdate, onNext }: Props) {
  const [channelId, setChannelId] = useState(session.channels[0]?.id || "");
  const [maxBoost, setMaxBoost] = useState(session.max_boost_db || 4.5);
  const [maxBands, setMaxBands] = useState<number>(() => defaultMaxPeqBandsForSession(session));
  const [targetLevelOffsetDb, setTargetLevelOffsetDb] = useState<number | null>(
    () => session.target_level_offset_db ?? null
  );
  const [cutOnly, setCutOnly] = useState<boolean>(() => Boolean(session.cut_only));
  const [rolloffProtection, setRolloffProtection] = useState<boolean>(() => session.rolloff_protection ?? true);
  const [protectiveHpfEnabled, setProtectiveHpfEnabled] = useState<boolean>(
    () => session.protective_hpf_enabled ?? true
  );
  const [protectiveHpfHz, setProtectiveHpfHz] = useState<number | null>(() => session.protective_hpf_hz ?? null);
  const [protectiveHpfSlopeDb, setProtectiveHpfSlopeDb] = useState<number>(() => session.protective_hpf_slope_db || 12);
  const [cutOnlyNotice, setCutOnlyNotice] = useState<string | null>(null);
  const [powerAverages, setPowerAverages] = useState<number | "auto">("auto");
  const [eqPassNum, setEqPassNum] = useState<number>(1);
  const [showOppositeDelta, setShowOppositeDelta] = useState(true);
  const [hiddenChartChannels, setHiddenChartChannels] = useState<Set<string>>(() => new Set());
  const [showRawCurve, setShowRawCurve] = useState(true);
  const [showAfterCurve, setShowAfterCurve] = useState(true);
  const [showTargetCurve, setShowTargetCurve] = useState(true);
  const [showPeqFilters, setShowPeqFilters] = useState(false);
  const [showAnnotations, setShowAnnotations] = useState(false);
  const [showAmbientFloor, setShowAmbientFloor] = useState(false);
  const [ambientPlot, setAmbientPlot] = useState<TracePlotData | null>(null);
  const [exportNotice, setExportNotice] = useState<string | null>(null);
  const [mmmCountsByCh, setMmmCountsByCh] = useState<Record<string, number>>({});
  const [plotsByCh, setPlotsByCh] = useState<Record<string, TracePlotData>>({});
  const [resultsByCh, setResultsByCh] = useState<Record<string, SolveEqResponse>>({});
  const [pairTargets, setPairTargets] = useState<PairTargetsResponse | null>(null);
  const [snrResult, setSnrResult] = useState<SnrCheckResult | null>(null);
  const [safetyWarnings, setSafetyWarnings] = useState<string[]>([]);
  const [rewFreeChecklist, setRewFreeChecklist] = useState<string | null>(null);
  const [eqWarnings, setEqWarnings] = useState<string[]>([]);
  const [batchSummary, setBatchSummary] = useState<{
    solved: number;
    skipped: number;
    limiting?: string | null;
    shiftDb: number;
  } | null>(null);
  const [headroom, setHeadroom] = useState<SystemHeadroomPlan | null>(null);
  const [mutePrompt, setMutePrompt] = useState<MutePromptTarget | null>(null);
  const [pendingDipOffers, setPendingDipOffers] = useState<LrDipCompensationOffer[]>([]);
  const [appliedMirrorByPair, setAppliedMirrorByPair] = useState<Record<string, LrDipCompensationOffer>>(() =>
    extractAppliedMirrors(session)
  );
  const [mirrorBusy, setMirrorBusy] = useState(false);
  const [measuringId, setMeasuringId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const peqFileRef = useRef<HTMLInputElement | null>(null);
  const solveSeqRef = useRef(0);
  const solvingRef = useRef(false);
  const queuedSolveRef = useRef<{
    maxBands: number;
    targetLevelOffsetDb: number | null;
    cutOnly: boolean;
    rolloffProtection: boolean;
    protectiveHpfEnabled: boolean;
    protectiveHpfHz: number | null;
    protectiveHpfSlopeDb: number;
  } | null>(null);

  const loadWorkspaceData = useCallback(async () => {
    try {
      const [allTraces, pairData, hr] = await Promise.all([
        api.listTraces(session.session_id),
        api.getPairTargets(session.session_id).catch(() => null),
        api.getHeadroom(session.session_id).catch(() => null),
      ]);
      if (pairData) setPairTargets(pairData);
      if (hr) setHeadroom(hr);

      const mmmTraces = allTraces.filter((t) => t.stage === "mmm_eq");
      const counts: Record<string, number> = {};
      const latestByCh: Record<string, string> = {};
      for (const tr of mmmTraces) {
        if (tr.channel_id) {
          counts[tr.channel_id] = (counts[tr.channel_id] || 0) + 1;
          latestByCh[tr.channel_id] = tr.trace_id;
        }
      }
      setMmmCountsByCh(counts);
      const entries = await Promise.all(
        Object.entries(latestByCh).map(async ([cid, tid]) => {
          const p = await api.getTracePlot(session.session_id, tid).catch(() => null);
          return [cid, p] as const;
        })
      );
      const nextPlots: Record<string, TracePlotData> = {};
      for (const [cid, p] of entries) {
        if (p) nextPlots[cid] = p;
      }
      setPlotsByCh(nextPlots);

      const ambTrace = allTraces.filter((t) => t.stage === "ambient_baseline").pop() || null;
      if (ambTrace) {
        const ambPlot = await api.getTracePlot(session.session_id, ambTrace.trace_id).catch(() => null);
        setAmbientPlot(ambPlot);
      } else {
        setAmbientPlot(null);
      }
    } catch {
      // Initial fetch failure is surfaced only on user action
    }
  }, [session.session_id]);

  const channelSig = session.channels.map((c) => c.id).join(",");

  useEffect(() => {
    solveSeqRef.current += 1;
    queuedSolveRef.current = null;
    setResultsByCh({});
    setPlotsByCh({});
    setMmmCountsByCh({});
    setBatchSummary(null);
    setPendingDipOffers([]);
    setHiddenChartChannels(new Set());
    setAmbientPlot(null);
    setShowAmbientFloor(false);
    setExportNotice(null);
    setCutOnlyNotice(null);
    setMaxBands(defaultMaxPeqBandsForSession(session));
    setTargetLevelOffsetDb(session.target_level_offset_db ?? null);
    setCutOnly(Boolean(session.cut_only));
    setRolloffProtection(session.rolloff_protection ?? true);
    setProtectiveHpfEnabled(session.protective_hpf_enabled ?? true);
    setProtectiveHpfHz(session.protective_hpf_hz ?? null);
    setProtectiveHpfSlopeDb(session.protective_hpf_slope_db || 12);
    setChannelId((prev) => (session.channels.some((c) => c.id === prev) ? prev : session.channels[0]?.id || ""));
  }, [session.session_id, session.tuning_mode, channelSig]);

  useEffect(() => {
    loadWorkspaceData();
  }, [loadWorkspaceData, session.selected_target_curve_id, session.tuning_mode, channelSig]);

  useEffect(() => {
    setAppliedMirrorByPair(extractAppliedMirrors(session));
  }, [session.session_id]);

  useEffect(() => {
    const resMap = session.lr_dip_resolution_by_pair;
    if (!resMap || Object.keys(resMap).length === 0) return;
    setAppliedMirrorByPair((prev) => {
      const next = { ...prev };
      let changed = false;
      for (const [pairKey, rec] of Object.entries(resMap)) {
        if (rec?.status === "applied" && rec.offer) {
          if (next[pairKey] !== rec.offer) {
            next[pairKey] = rec.offer;
            changed = true;
          }
        } else if (next[pairKey]) {
          delete next[pairKey];
          changed = true;
        }
      }
      return changed ? next : prev;
    });
  }, [session.lr_dip_resolution_by_pair]);

  const handleStrategyChange = async (strategy: "bypass" | "subtract_imported") => {
    setErr(null);
    try {
      const updated = await api.updateSession(session.session_id, { iterate_eq_strategy: strategy });
      onSessionUpdate(updated);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const handleImportChannelPeq = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file || !channelId) return;
    setErr(null);
    try {
      const content = await file.text();
      const updated = await api.importChannelPeq(session.session_id, channelId, file.name, content);
      onSessionUpdate(updated);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      if (peqFileRef.current) peqFileRef.current.value = "";
    }
  };

  const executeMmmCapture = async (cid: string) => {
    setErr(null);
    setMeasuringId(cid);
    setChannelId(cid);
    try {
      const res = await api.measureMmm(session.session_id, {
        channel_id: cid,
        duration_s: 6.0,
        averages: 30,
        use_mock: useMock,
      });
      setSnrResult(res.snr_check || null);
      if (res.rew_free_manual_rta_required && res.rew_free_rta_checklist) {
        setRewFreeChecklist(res.rew_free_rta_checklist);
      }
      if (res.safety_warnings?.length) {
        setSafetyWarnings(res.safety_warnings);
      } else if (res.wrong_speaker_suspected) {
        setSafetyWarnings(["This doesn't look like the selected speaker — check your DSP mutes."]);
      } else {
        setSafetyWarnings([]);
      }
      const [plot, updatedPairs] = await Promise.all([
        api.getTracePlot(session.session_id, res.trace.trace_id),
        api.getPairTargets(session.session_id).catch(() => null),
      ]);
      setPlotsByCh((prev) => ({ ...prev, [cid]: plot }));
      setMmmCountsByCh((prev) => ({ ...prev, [cid]: (prev[cid] || 0) + 1 }));
      const capturedCh = session.channels.find((c) => c.id === cid);
      if (capturedCh) {
        setPendingDipOffers((prev) => prev.filter((o) => o.pair_key !== capturedCh.pair_key));
        setAppliedMirrorByPair((prev) => {
          if (!prev[capturedCh.pair_key]) return prev;
          const next = { ...prev };
          delete next[capturedCh.pair_key];
          return next;
        });
      }
      if (updatedPairs) setPairTargets(updatedPairs);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setMeasuringId(null);
    }
  };

  const handleResetChannel = async (cid: string) => {
    setErr(null);
    try {
      const res = await api.resetChannelMmmTraces(session.session_id, cid);
      setMmmCountsByCh((prev) => ({ ...prev, [cid]: 0 }));
      setPlotsByCh((prev) => {
        const next = { ...prev };
        delete next[cid];
        return next;
      });
      setResultsByCh((prev) => {
        const next = { ...prev };
        delete next[cid];
        return next;
      });
      const resetCh = session.channels.find((c) => c.id === cid);
      if (resetCh) {
        setPendingDipOffers((prev) => prev.filter((o) => o.pair_key !== resetCh.pair_key));
        setAppliedMirrorByPair((prev) => {
          if (!prev[resetCh.pair_key]) return prev;
          const next = { ...prev };
          delete next[resetCh.pair_key];
          return next;
        });
      }
      onSessionUpdate(res.session);
      api.getPairTargets(session.session_id).then(setPairTargets).catch(() => {});
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const handleMmmCapture = (cid: string) => {
    setChannelId(cid);
    const ch = session.channels.find((c) => c.id === cid);
    if (!ch) return;
    if (isFastModeEnabled(session.session_id)) {
      executeMmmCapture(cid);
      return;
    }
    setMutePrompt({
      targetLabel: ch.label,
      channelId: ch.id,
      actionLabel: `Capture MMM (${ch.label})`,
      onReady: () => executeMmmCapture(cid),
    });
  };

  const handleSolveOne = async (targetCid?: string, budgetOverride?: number, refineInPlace = true) => {
    const cid = targetCid || channelId;
    if (!cid) return;
    const effBudget = budgetOverride ?? maxBands;
    const seq = ++solveSeqRef.current;
    solvingRef.current = true;
    setChannelId(cid);
    setBusy(true);
    setErr(null);
    setBatchSummary(null);
    try {
      const res = await api.solveEq(session.session_id, {
        channel_id: cid,
        target_curve_id: session.selected_target_curve_id,
        max_boost_db: maxBoost,
        max_bands: effBudget,
        target_level_offset_db: targetLevelOffsetDb,
        cut_only: cutOnly,
        rolloff_protection: rolloffProtection,
        protective_hpf_enabled: protectiveHpfEnabled,
        protective_hpf_hz: protectiveHpfHz,
        protective_hpf_slope_db: protectiveHpfSlopeDb,
        higher_accuracy: powerAverages === "auto" || powerAverages >= 2,
        power_averages: powerAverages === "auto" ? undefined : powerAverages,
        use_weakest_speaker_leveling: true,
        refine_in_place: refineInPlace,
      });
      if (seq !== solveSeqRef.current) return;
      setResultsByCh((prev) => ({ ...prev, [cid]: res }));
      const soloWarnings = [...(res.warnings || [])];
      if (res.lr_divergence_warning && !soloWarnings.includes(res.lr_divergence_warning)) {
        soloWarnings.push(res.lr_divergence_warning);
      }
      setEqWarnings(soloWarnings);
      if (res.headroom) setHeadroom(res.headroom);
      if (res.lr_dip_compensation_offer) {
        const offer = res.lr_dip_compensation_offer;
        setPendingDipOffers((prev) => [...prev.filter((o) => o.pair_key !== offer.pair_key), offer]);
      }
      onSessionUpdate(res.session);
      api.getPairTargets(session.session_id).then(setPairTargets).catch(() => {});
    } catch (ex) {
      if (seq === solveSeqRef.current) {
        setErr(ex instanceof Error ? ex.message : String(ex));
      }
    } finally {
      solvingRef.current = false;
      const pending = queuedSolveRef.current;
      if (pending !== null) {
        queuedSolveRef.current = null;
        void requestEqSolve(pending);
      } else {
        setBusy(false);
      }
    }
  };

  const applyBatchSolveResult = (res: Awaited<ReturnType<typeof api.solveAllEq>>) => {
    setResultsByCh((prev) => {
      const nextMap: Record<string, SolveEqResponse> = { ...prev };
      for (const item of res.results) {
        nextMap[item.channel_id] = item;
      }
      return nextMap;
    });
    if (res.solved_channel_ids.length > 0) {
      setChannelId((prev) => (res.results.some((r) => r.channel_id === prev) ? prev : res.solved_channel_ids[0]));
    }
    setBatchSummary({
      solved: res.solved_channel_ids.length,
      skipped: res.skipped_channel_ids.length,
      limiting: res.limiting_channel_label,
      shiftDb: res.target_shift_db,
    });
    if (res.headroom) setHeadroom(res.headroom);
    const combinedWarnings = [...(res.warnings || []), ...Object.values(res.lr_divergence_warnings || {})];
    for (const item of res.results) {
      if (item.lr_divergence_warning && !combinedWarnings.includes(item.lr_divergence_warning)) {
        combinedWarnings.push(item.lr_divergence_warning);
      }
      for (const w of item.warnings || []) {
        if (!combinedWarnings.includes(w)) combinedWarnings.push(w);
      }
    }
    setEqWarnings(Array.from(new Set(combinedWarnings)));
    const batchOffers = Object.values(res.lr_dip_compensation_offers || {});
    if (batchOffers.length > 0) {
      setPendingDipOffers((prev) => {
        const incomingKeys = new Set(batchOffers.map((o) => o.pair_key));
        return [...prev.filter((o) => !incomingKeys.has(o.pair_key)), ...batchOffers];
      });
    }
    onSessionUpdate(res.session);
    api.getPairTargets(session.session_id).then(setPairTargets).catch(() => {});
  };

  const handleSolveAll = async (
    budgetOverride?: number,
    refineInPlace = true,
    targetOverride?: number | null,
    cutOnlyOverride?: boolean,
    rolloffOverride?: boolean,
    protEnabledOverride?: boolean,
    protHzOverride?: number | null,
    protSlopeOverride?: number
  ) => {
    const effBudget = budgetOverride ?? maxBands;
    const effTarget = targetOverride !== undefined ? targetOverride : targetLevelOffsetDb;
    const effCutOnly = cutOnlyOverride !== undefined ? cutOnlyOverride : cutOnly;
    const effRolloff = rolloffOverride !== undefined ? rolloffOverride : rolloffProtection;
    const effProtEnabled = protEnabledOverride !== undefined ? protEnabledOverride : protectiveHpfEnabled;
    const effProtHz = protHzOverride !== undefined ? protHzOverride : protectiveHpfHz;
    const effProtSlope = protSlopeOverride !== undefined ? protSlopeOverride : protectiveHpfSlopeDb;
    const seq = ++solveSeqRef.current;
    solvingRef.current = true;
    setBusy(true);
    setErr(null);
    try {
      const res = await api.solveAllEq(session.session_id, {
        target_curve_id: session.selected_target_curve_id,
        max_boost_db: maxBoost,
        max_bands: effBudget,
        target_level_offset_db: effTarget,
        cut_only: effCutOnly,
        rolloff_protection: effRolloff,
        protective_hpf_enabled: effProtEnabled,
        protective_hpf_hz: effProtHz,
        protective_hpf_slope_db: effProtSlope,
        higher_accuracy: powerAverages === "auto" || powerAverages >= 2,
        power_averages: powerAverages === "auto" ? undefined : powerAverages,
        use_weakest_speaker_leveling: true,
        refine_in_place: refineInPlace,
      });
      if (seq !== solveSeqRef.current) return;
      applyBatchSolveResult(res);
    } catch (ex) {
      if (seq === solveSeqRef.current) {
        setErr(ex instanceof Error ? ex.message : String(ex));
      }
    } finally {
      solvingRef.current = false;
      const pending = queuedSolveRef.current;
      if (pending !== null) {
        queuedSolveRef.current = null;
        void requestEqSolve(pending);
      } else {
        setBusy(false);
      }
    }
  };

  const requestEqSolve = async (overrides: {
    maxBands?: number;
    targetLevelOffsetDb?: number | null;
    cutOnly?: boolean;
    rolloffProtection?: boolean;
    protectiveHpfEnabled?: boolean;
    protectiveHpfHz?: number | null;
    protectiveHpfSlopeDb?: number;
  }) => {
    const nextMaxBands = overrides.maxBands ?? maxBands;
    const nextTargetOffset =
      overrides.targetLevelOffsetDb !== undefined ? overrides.targetLevelOffsetDb : targetLevelOffsetDb;
    const nextCutOnly = overrides.cutOnly !== undefined ? overrides.cutOnly : cutOnly;
    const nextRolloff =
      overrides.rolloffProtection !== undefined ? overrides.rolloffProtection : rolloffProtection;
    const nextProtEnabled =
      overrides.protectiveHpfEnabled !== undefined ? overrides.protectiveHpfEnabled : protectiveHpfEnabled;
    const nextProtHz =
      overrides.protectiveHpfHz !== undefined ? overrides.protectiveHpfHz : protectiveHpfHz;
    const nextProtSlope =
      overrides.protectiveHpfSlopeDb !== undefined ? overrides.protectiveHpfSlopeDb : protectiveHpfSlopeDb;

    setMaxBands(nextMaxBands);
    setTargetLevelOffsetDb(nextTargetOffset);
    setCutOnly(nextCutOnly);
    setRolloffProtection(nextRolloff);
    setProtectiveHpfEnabled(nextProtEnabled);
    setProtectiveHpfHz(nextProtHz);
    setProtectiveHpfSlopeDb(nextProtSlope);

    const hasMeasured = session.channels.some((c) => Boolean(plotsByCh[c.id])) || Object.keys(resultsByCh).length > 0;
    if (!hasMeasured) {
      try {
        const upd = await api.updateSession(session.session_id, {
          max_peq_bands_per_channel: nextMaxBands,
          target_level_offset_db: nextTargetOffset,
          cut_only: nextCutOnly,
          rolloff_protection: nextRolloff,
          protective_hpf_enabled: nextProtEnabled,
          protective_hpf_hz: nextProtHz,
          protective_hpf_slope_db: nextProtSlope,
        });
        onSessionUpdate(upd);
      } catch {
        // ignore background pref save failure
      }
      return;
    }
    if (solvingRef.current) {
      queuedSolveRef.current = {
        maxBands: nextMaxBands,
        targetLevelOffsetDb: nextTargetOffset,
        cutOnly: nextCutOnly,
        rolloffProtection: nextRolloff,
        protectiveHpfEnabled: nextProtEnabled,
        protectiveHpfHz: nextProtHz,
        protectiveHpfSlopeDb: nextProtSlope,
      };
      return;
    }
    await handleSolveAll(
      nextMaxBands,
      false,
      nextTargetOffset,
      nextCutOnly,
      nextRolloff,
      nextProtEnabled,
      nextProtHz,
      nextProtSlope
    );
  };

  const applyMirrorUpdateToChannel = (res: Awaited<ReturnType<typeof api.applyMirrorDip>>) => {
    const chId = res.stronger_channel_id;
    if (chId) {
      setResultsByCh((prev) => {
        const cur = prev[chId];
        if (!cur) return prev;
        return {
          ...prev,
          [chId]: {
            ...cur,
            bands: res.bands,
            frequencies_hz: res.frequencies_hz.length ? res.frequencies_hz : cur.frequencies_hz,
            predicted_db: res.predicted_db.length ? res.predicted_db : cur.predicted_db,
            dsp_card: res.dsp_card || cur.dsp_card,
            headroom: res.headroom ?? cur.headroom,
            lr_dip_compensation_offer: null,
            session: res.session,
          },
        };
      });
    }
    if (res.headroom) setHeadroom(res.headroom);
    onSessionUpdate(res.session);
  };

  const handleMirrorDecision = async (offer: LrDipCompensationOffer, apply: boolean) => {
    setMirrorBusy(true);
    setErr(null);
    try {
      const res = await api.applyMirrorDip(session.session_id, {
        pair_key: offer.pair_key,
        apply,
      });
      applyMirrorUpdateToChannel(res);
      if (apply) {
        setAppliedMirrorByPair((prev) => ({ ...prev, [offer.pair_key]: offer }));
      }
      setPendingDipOffers((prev) => prev.filter((o) => o.pair_key !== offer.pair_key));
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setMirrorBusy(false);
    }
  };

  const handleUndoMirror = async (pairKey: string) => {
    setMirrorBusy(true);
    setErr(null);
    try {
      const res = await api.applyMirrorDip(session.session_id, {
        pair_key: pairKey,
        apply: false,
        undo: true,
      });
      applyMirrorUpdateToChannel(res);
      setAppliedMirrorByPair((prev) => {
        const next = { ...prev };
        delete next[pairKey];
        return next;
      });
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setMirrorBusy(false);
    }
  };

  const activeCh = session.channels.find((c) => c.id === channelId) || session.channels[0] || null;
  const result = activeCh ? resultsByCh[activeCh.id] || null : null;
  const activePlot = activeCh ? plotsByCh[activeCh.id] || null : null;
  const oppositeCh = activeCh
    ? session.channels.find((c) => c.id !== activeCh.id && c.pair_key === activeCh.pair_key) || null
    : null;
  const oppositePlot = oppositeCh ? plotsByCh[oppositeCh.id] || null : null;

  // Immediate per-speaker target curve & pre-solve response preview (works even before measurement!)
  const preSolveChart = useMemo(() => {
    if (result || !activeCh || !pairTargets) return null;
    const pairSpec = pairTargets.pairs.find((p) => p.pair_key === activeCh.pair_key);
    if (!pairSpec || !pairTargets.frequencies_hz.length) return null;

    if (!activePlot?.fr?.frequencies_hz?.length) {
      return {
        freqs: pairTargets.frequencies_hz,
        raw: undefined as number[] | undefined,
        targetDb: pairSpec.offsets_db,
        unshiftedTargetDb: undefined,
      };
    }

    const freqs = activePlot.fr.frequencies_hz;
    const raw = activePlot.fr.magnitude_db;
    const basePairOffsets = freqs.map((f) => interpLog(pairTargets.frequencies_hz, pairSpec.offsets_db, f));
    const align = pairTargets.system_alignment;
    let offsetDb: number;
    if (align) {
      offsetDb = align.system_offset_db;
    } else {
      const hpf = pairSpec.hpf_hz ? pairSpec.hpf_hz * 1.25 : 200;
      const lpf = pairSpec.lpf_hz ? pairSpec.lpf_hz * 0.8 : 4000;
      const diffs = freqs
        .map((f, i) => (f >= hpf && f <= lpf ? raw[i] - basePairOffsets[i] : null))
        .filter((v): v is number => v !== null);
      offsetDb = diffs.length ? median(diffs) : median(raw);
    }
    const shifted = basePairOffsets.map((v) => v + offsetDb);
    const unshifted =
      align && align.downward_shift_db > 0.05
        ? shifted.map((v) => v + align.downward_shift_db)
        : undefined;
    return { freqs, raw, targetDb: shifted, unshiftedTargetDb: unshifted };
  }, [result, activePlot, activeCh, pairTargets]);

  const measuredCount = session.channels.filter((c) => Boolean(plotsByCh[c.id])).length;
  const align = pairTargets?.system_alignment;
  const limitingLabel = result?.limiting_channel_label || batchSummary?.limiting || align?.limiting_channel_label || null;
  const shiftDb = result?.target_shift_db ?? batchSummary?.shiftDb ?? align?.downward_shift_db ?? 0;

  const activeOffer = pendingDipOffers[0] || null;
  const appliedMirrors = Object.values(appliedMirrorByPair);

  return (
    <>
      <ChannelMutePrompt
        sessionId={session.session_id}
        target={mutePrompt}
        onClose={() => setMutePrompt(null)}
      />

      {activeOffer && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Center Image Recommendation: Match Left & Right?"
          className="utt-modal-backdrop"
        >
          <div className="utt-modal-card">
            <div
              className="utt-modal-header"
              style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}
            >
              <span className="badge info">Center Image Assist</span>
              {pendingDipOffers.length > 1 && (
                <span className="badge muted">1 of {pendingDipOffers.length}</span>
              )}
            </div>
            <h3 style={{ margin: "0 0 0.5rem 0", fontSize: "1.05rem", color: "var(--text-heading)" }}>
              Center Image Recommendation: Match Left &amp; Right?
            </h3>
            <p style={{ margin: "0 0 0.65rem 0", fontSize: "0.86rem", color: "#cfd6e2", lineHeight: 1.45 }}>
              {activeOffer.summary}
            </p>
            <div
              className="banner info"
              style={{ marginBottom: "0.9rem", fontSize: "0.82rem", justifyContent: "space-between" }}
            >
              <span>
                Proposed Cut on <strong>{activeOffer.stronger_channel_label}</strong>
              </span>
              <span className="mono">
                {activeOffer.proposed_cut_db.toFixed(1)} dB @ {Math.round(activeOffer.center_hz)} Hz · Q{" "}
                {activeOffer.proposed_q.toFixed(1)}
              </span>
            </div>
            <div className="row" style={{ justifyContent: "flex-end", gap: "0.55rem", flexWrap: "wrap" }}>
              <button
                type="button"
                className="btn"
                disabled={mirrorBusy}
                onClick={() => handleMirrorDecision(activeOffer, false)}
              >
                No, Don&apos;t Compensate
              </button>
              <button
                type="button"
                className="btn primary"
                disabled={mirrorBusy}
                onClick={() => handleMirrorDecision(activeOffer, true)}
              >
                {mirrorBusy ? "Applying..." : "Yes, Compensate (Recommended)"}
              </button>
            </div>
          </div>
        </div>
      )}

      <StepShell
        step={7}
        title={`Unsmoothed-Aware EQ Engine (Pass ${eqPassNum})`}
        subtitle="Keep HPF & LPF ON, click any speaker to inspect its target/measured curve, capture MMM, and solve EQ below."
        stepTitle="Unsmoothed EQ"
        tags={[
          {
            label: "Ear-Swirl MMM",
            tone: "ok",
            tooltip: "Moving Mic Method: alternating 6-loop ear-swirls (~30 averages per capture).",
          },
          {
            label: "Crossovers (HPF + LPF) ON",
            tone: "ok",
            tooltip: "Keep both HPF and LPF ON during Step 7 so EQ matches the acoustic response over your crossovers.",
          },
          {
            label: `${powerAverages === "auto" ? "All-Trace Avg (2+ Rec.)" : `${powerAverages}-Trace Avg`} · Comfortably Loud`,
            tone: "info",
            tooltip:
              "Measures at comfortably loud locked volume (Steps 0 & 3 are the only max-clean-volume steps; UTT's 15 dB SNR check alerts you if too quiet) and power-averages multiple captures.",
          },
        ]}
        guideContent={
          <div style={{ display: "flex", flexDirection: "column", gap: "0.65rem", fontSize: "0.84rem" }}>
            <ol style={{ margin: 0, paddingLeft: "1.2rem", display: "grid", gap: "0.25rem" }}>
              <li>
                <strong>Keep HPF &amp; LPF Active (Comfortably Loud Volume):</strong> Leave all High-Pass and Low-Pass
                crossovers ON — EQ adjusts each speaker on top of its active crossover response to meet its acoustic pair
                target curve. Measure at comfortably loud locked volume (UTT&apos;s automatic 15 dB SNR check alerts if
                too quiet).
              </li>
              <li>
                <strong>Inspect &amp; Capture:</strong> Click any speaker row to preview its target curve. Re-capture
                MMM if needed (2-measurement power averaging is enabled by default for stability).
              </li>
              <li>
                <strong>Solve Below:</strong> Press <strong>Solve All Measured Channels</strong> below the checklist.
                UTT masks narrow cancellation nulls, cuts reflection spikes first, and anchors the target level down to
                your weakest speaker.
              </li>
            </ol>
            <VisualGuide variant="mmm_swirl" />
          </div>
        }
      >
        {/* System Target Alignment Card */}
        <div
          className="banner info"
          style={{
            flexDirection: "column",
            alignItems: "stretch",
            gap: "0.35rem",
            background: "#151922",
            borderColor: "rgba(126, 226, 184, 0.28)",
          }}
        >
          <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.4rem" }}>
            <strong style={{ color: "var(--text-heading)" }}>
              System Target Alignment · <span className="mono">{session.selected_target_curve_id}</span>
            </strong>
            {limitingLabel ? (
              <span className="badge ok">
                Anchor: {limitingLabel} ({shiftDb > 0.05 ? `-${shiftDb.toFixed(1)} dB shift` : "reference ceiling"})
              </span>
            ) : (
              <span className="badge muted">Waiting for MMM traces</span>
            )}
          </div>
          <div style={{ fontSize: "0.82rem", color: "#cfd6e2" }}>
            {align?.explanation ||
              "Lowering the target curve to match your weakest speaker instead of over-boosting it to keep up with the rest."}
          </div>
        </div>

        {err && <div className="banner danger">{err}</div>}
        {rewFreeChecklist && <div className="banner warn">{rewFreeChecklist}</div>}
        {snrResult?.warning && <div className="banner warn">{snrResult.warning}</div>}
        {safetyWarnings.map((w, i) => (
          <div key={`s7-sw-${i}`} className="banner warn">
            <strong>Sweep Safety Check:</strong> {w}
          </div>
        ))}
        {eqWarnings.map((w, i) => (
          <div key={`s7-ew-${i}`} className="banner warn">
            <strong>Crossover Detector:</strong> {w}
          </div>
        ))}

        {session.tuning_mode === "iterate" && (
          <div className="banner warn" style={{ flexDirection: "column", alignItems: "stretch", gap: "0.5rem" }}>
            <div>
              <strong>Iterate Mode EQ Rule (Avoid Double-Filtering):</strong> Pick one path before measuring/solving:
            </div>
            <div className="row" style={{ gap: "0.65rem", flexWrap: "wrap" }}>
              <label className="row" style={{ gap: "0.35rem", cursor: "pointer", fontSize: "0.82rem" }}>
                <input
                  type="radio"
                  name="iterate-eq-strategy"
                  checked={(session.iterate_eq_strategy || "bypass") === "bypass"}
                  onChange={() => handleStrategyChange("bypass")}
                />
                <span>(a) Temporarily bypass/flatten DSP EQ before measuring (keep HPF/LPF ON)</span>
              </label>
              <label className="row" style={{ gap: "0.35rem", cursor: "pointer", fontSize: "0.82rem" }}>
                <input
                  type="radio"
                  name="iterate-eq-strategy"
                  checked={session.iterate_eq_strategy === "subtract_imported"}
                  onChange={() => handleStrategyChange("subtract_imported")}
                />
                <span>(b) Import existing REW PEQ (.txt) so UTT subtracts them into one unified filter set</span>
              </label>
            </div>
            {session.iterate_eq_strategy === "subtract_imported" && (
              <div className="row" style={{ gap: "0.45rem", fontSize: "0.8rem" }}>
                <input
                  ref={peqFileRef}
                  type="file"
                  accept=".txt"
                  style={{ display: "none" }}
                  onChange={handleImportChannelPeq}
                />
                <button type="button" className="btn sm" onClick={() => peqFileRef.current?.click()}>
                  Import Existing PEQ (.txt) for {channelId}
                </button>
                {(session.imported_peq_by_channel?.[channelId]?.length || 0) > 0 && (
                  <>
                    <span className="badge ok">
                      {session.imported_peq_by_channel![channelId].length} active filters will be subtracted
                    </span>
                    <button
                      type="button"
                      className="btn sm danger"
                      onClick={() => api.clearChannelPeq(session.session_id, channelId).then(onSessionUpdate)}
                    >
                      Clear
                    </button>
                  </>
                )}
              </div>
            )}
          </div>
        )}

        {/* Visible Channel Checklist */}
        <div style={{ display: "flex", flexDirection: "column", gap: "0.4rem" }}>
          <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.4rem" }}>
            <strong style={{ fontSize: "0.86rem" }}>
              Channel Checklist ({measuredCount}/{session.channels.length} measured) — click a channel to inspect
            </strong>
            <div className="row" style={{ gap: "0.4rem" }}>
              <a className="btn sm" href={api.getAllPeqZipUrl(session.session_id)} download>
                All Formats (.zip)
              </a>
              {result && (
                <>
                  <a className="btn sm" href={api.getChannelPeqUrl(session.session_id, result.channel_id)} download>
                    REW .txt
                  </a>
                  <a className="btn sm" href={api.getMiniDspBiquadUrl(session.session_id, result.channel_id, 96000, "peq")} download>
                    MiniDSP 96k PEQ
                  </a>
                  <a className="btn sm" href={api.getHelixRewPeqUrl(session.session_id, result.channel_id)} download>
                    Helix REQ .txt
                  </a>
                  <button
                    type="button"
                    className="btn sm"
                    onClick={async () => {
                      setErr(null);
                      setExportNotice(null);
                      try {
                        const out = await exportEqualizerApoFile(session.session_id, result.channel_id);
                        if (!out.cancelled && out.savedPath) {
                          setExportNotice(`Saved Equalizer APO config to: ${out.savedPath}`);
                        }
                      } catch (ex) {
                        setErr(ex instanceof Error ? ex.message : String(ex));
                      }
                    }}
                  >
                    EqAPO .txt
                  </button>
                </>
              )}
            </div>
          </div>
          {exportNotice && <div className="banner ok">{exportNotice}</div>}

          {session.channels.map((ch) => {
            const isSelected = activeCh?.id === ch.id;
            const captureCount = mmmCountsByCh[ch.id] ?? (plotsByCh[ch.id] ? 1 : 0);
            const isMeasured = captureCount > 0;
            const isSolved = Boolean(resultsByCh[ch.id]);
            const isLimiting =
              limitingLabel === ch.label ||
              align?.limiting_channel_id === ch.id ||
              result?.limiting_channel_id === ch.id;
            const avgLabel = captureCount >= 2 ? `${captureCount}/${captureCount}` : `${captureCount}/2`;

            return (
              <div
                key={ch.id}
                className="ch-row"
                onClick={() => setChannelId(ch.id)}
                style={{
                  cursor: "pointer",
                  borderColor: isSelected ? "var(--border-strong)" : undefined,
                  background: isSelected ? "#181b21" : undefined,
                }}
              >
                <div className="row" style={{ gap: "0.45rem", flexWrap: "wrap" }}>
                  <strong style={{ color: isSelected ? "var(--text-heading)" : "var(--text)" }}>
                    {ch.label}
                  </strong>
                  <span className="badge muted">
                    HPF {ch.dsp_state.hpf_hz ? `${ch.dsp_state.hpf_hz} Hz` : "Active"} ·{" "}
                    {ch.dsp_state.lpf_hz
                      ? `LPF ${ch.dsp_state.lpf_hz} Hz`
                      : ch.driver_type === "tweeter"
                      ? "Full-band top"
                      : "LPF Pending"}
                  </span>
                  <span
                    className={`badge ${captureCount >= 2 ? "ok" : captureCount === 1 ? "info" : "muted"}`}
                    title={
                      captureCount === 1
                        ? "1 of 2 recommended captures taken — take another measurement for accuracy (you can also solve with 1)"
                        : `${captureCount} MMM capture(s) ready for power averaging`
                    }
                  >
                    {avgLabel}
                  </span>
                  {captureCount === 1 && (
                    <span className="muted" style={{ fontSize: "0.75rem" }}>
                      Take another measurement for accuracy
                    </span>
                  )}
                  {isSolved && <span className="badge ok">EQ Solved ✓</span>}
                  {Boolean(
                    resultsByCh[ch.id]?.is_pass2_refinement ||
                      resultsByCh[ch.id]?.refined_in_place ||
                      eqPassNum >= 2 ||
                      (session.peq_applied_during_trace_by_channel?.[ch.id]?.length ?? 0) > 0 ||
                      session.protective_hpf_applied_during_trace_by_channel?.[ch.id]
                  ) && <span className="badge warn">Pass 2 — Refinement</span>}
                  {isLimiting && <span className="badge warn">Weakest Anchor</span>}
                </div>

                <div className="row" style={{ gap: "0.35rem" }} onClick={(e) => e.stopPropagation()}>
                  <button
                    type="button"
                    className={`btn sm ${captureCount >= 2 ? "" : "primary"}`}
                    disabled={measuringId !== null}
                    onClick={() => handleMmmCapture(ch.id)}
                  >
                    {measuringId === ch.id
                      ? "Capturing..."
                      : isMeasured
                      ? `+ Add Avg (${captureCount + 1})`
                      : "Capture MMM"}
                  </button>
                  <button
                    type="button"
                    className="btn sm"
                    disabled={busy || !isMeasured}
                    onClick={() => handleSolveOne(ch.id)}
                  >
                    {resultsByCh[ch.id]?.is_pass2_refinement ||
                    resultsByCh[ch.id]?.refined_in_place ||
                    eqPassNum >= 2 ||
                    (session.peq_applied_during_trace_by_channel?.[ch.id]?.length ?? 0) > 0 ||
                    session.protective_hpf_applied_during_trace_by_channel?.[ch.id]
                      ? "Re-solve Pass 2 (Refine)"
                      : isSolved
                      ? "Re-solve EQ"
                      : "Solve EQ"}
                  </button>
                  <button
                    type="button"
                    className="icon-btn"
                    style={{ width: "26px", height: "26px", fontSize: "0.82rem" }}
                    disabled={busy || measuringId !== null || !isMeasured}
                    title="Reset / discard this speaker's MMM captures and re-measure"
                    aria-label={`Reset ${ch.label} MMM measurements`}
                    onClick={() => handleResetChannel(ch.id)}
                  >
                    ↺
                  </button>
                </div>
              </div>
            );
          })}
        </div>

        {/* Solve & Max Bands bar placed BELOW the measurement checklist */}
        {cutOnlyNotice && <div className="banner info">{cutOnlyNotice}</div>}
        {(() => {
          const activeBudgetRes = (activeCh && resultsByCh[activeCh.id]) || result;
          const detLf =
            activeBudgetRes?.detected_lf_rolloff_hz ??
            (activeCh ? session.detected_lf_rolloff_by_channel?.[activeCh.id] : undefined) ??
            null;
          const detHf =
            activeBudgetRes?.detected_hf_rolloff_hz ??
            (activeCh ? session.detected_hf_rolloff_by_channel?.[activeCh.id] : undefined) ??
            null;
          return (
            <MaxBandsControl
              budget={maxBands}
              usedBands={
                activeBudgetRes
                  ? activeBudgetRes.bands.filter((b) => b.change_status !== "removed").length
                  : null
              }
              rmsBeforeDb={activeBudgetRes?.rms_before_db ?? null}
              rmsAfterDb={activeBudgetRes?.rms_after_db ?? null}
              canSimplify={Object.keys(resultsByCh).length > 0 || measuredCount > 0}
              busy={busy}
              targetLevelOffsetDb={targetLevelOffsetDb}
              cutOnly={cutOnly}
              rolloffProtection={rolloffProtection}
              detectedLfRolloffHz={detLf}
              detectedHfRolloffHz={detHf}
              protectiveHpfEnabled={protectiveHpfEnabled}
              protectiveHpfHz={protectiveHpfHz}
              protectiveHpfSlopeDb={protectiveHpfSlopeDb}
              onSelectBudget={(nextBudget) => {
                void requestEqSolve({ maxBands: nextBudget });
              }}
              onSimplify={(nextBudget) => {
                void requestEqSolve({ maxBands: nextBudget });
              }}
              onChangeTargetLevel={(nextOffset) => {
                void requestEqSolve({ targetLevelOffsetDb: nextOffset });
              }}
              onToggleCutOnly={(nextCutOnly) => {
                setCutOnlyNotice(null);
                void requestEqSolve({ cutOnly: nextCutOnly });
              }}
              onToggleRolloffProtection={(nextEnabled) => {
                void requestEqSolve({ rolloffProtection: nextEnabled });
              }}
              onChangeProtectiveHpf={(patch) => {
                void requestEqSolve({
                  protectiveHpfEnabled: patch.enabled,
                  protectiveHpfHz: patch.hz,
                  protectiveHpfSlopeDb: patch.slopeDb,
                });
              }}
              extraSettings={
                <>
                  <label className="field">
                    <span>Max Boost Ceiling (+{maxBoost.toFixed(1)} dB)</span>
                    <input
                      type="range"
                      min="0"
                      max="6"
                      step="0.5"
                      value={maxBoost}
                      disabled={cutOnly}
                      onChange={(e) => setMaxBoost(Number(e.target.value))}
                    />
                  </label>
                  <label className="field">
                    Measurement Power Averages
                    <select
                      aria-label="Number of measurement power averages"
                      value={powerAverages}
                      onChange={(e) =>
                        setPowerAverages(e.target.value === "auto" ? "auto" : Number(e.target.value))
                      }
                    >
                      <option value="auto">Auto (Average All Captures · 2+ Recommended)</option>
                      <option value={1}>1 Trace (Single Capture)</option>
                      <option value={2}>2 Traces (Cap at 2)</option>
                      <option value={3}>3 Traces (Cap at 3)</option>
                      <option value={4}>4 Traces (Cap at 4)</option>
                    </select>
                  </label>
                </>
              }
            />
          );
        })()}
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button
            className="btn primary"
            onClick={() => handleSolveAll()}
            disabled={busy}
            title="Press after taking measurements"
          >
            {busy ? "Solving All..." : `Solve All Measured Channels (${measuredCount})`}
          </button>
        </div>

        {batchSummary && (
          <div className="banner ok">
            Solved EQ for <strong>{batchSummary.solved}</strong> channel(s)
            {batchSummary.skipped > 0 ? ` (${batchSummary.skipped} unmeasured skipped)` : ""}
            {batchSummary.limiting
              ? ` — Target anchored to weakest speaker (${batchSummary.limiting}, -${batchSummary.shiftDb.toFixed(1)} dB).`
              : "."}
          </div>
        )}

        {result?.lr_divergence_warning && (
          <div className="banner warn" style={{ fontSize: "0.82rem" }}>
            <div>
              <strong>L/R Center Focus Advisory:</strong>{" "}
              {result.lr_divergence_warning.replace(/^lr_divergence_warning:\s*/i, "")}
            </div>
          </div>
        )}

        {appliedMirrors.map((mirrorOffer) => (
          <div
            key={mirrorOffer.pair_key}
            className="banner ok"
            style={{ fontSize: "0.82rem", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}
          >
            <span>
              <strong>Center-Image Mirror Cut Active:</strong> {mirrorOffer.stronger_channel_label} gently matched (
              {mirrorOffer.proposed_cut_db.toFixed(1)} dB @ {Math.round(mirrorOffer.center_hz)} Hz, Q{" "}
              {mirrorOffer.proposed_q.toFixed(1)}).
            </span>
            <button
              type="button"
              className="btn sm"
              disabled={mirrorBusy}
              onClick={() => handleUndoMirror(mirrorOffer.pair_key)}
            >
              {mirrorBusy ? "Undoing..." : "Undo"}
            </button>
          </div>
        ))}

        {/* Interactive Multi-Speaker / Per-Speaker Graph */}
        {(result || preSolveChart || Object.keys(plotsByCh).length > 0) && activeCh && (() => {
          const familyById: Record<string, SpeakerColorFamily> = Object.fromEntries(
            session.channels.map((c, idx) => [c.id, getSpeakerColorFamily(idx)])
          );
          const measuredChartChannels = session.channels.filter((c) => Boolean(resultsByCh[c.id] || plotsByCh[c.id]?.fr));
          const measuredChartIds = measuredChartChannels.map((c) => c.id);
          const legendItems = measuredChartChannels.map((c) => ({
            id: c.id,
            label: c.label,
            color: familyById[c.id]?.raw || COMPARE_PALETTE[0],
          }));
          const visibleChartChannels = measuredChartChannels.filter((c) => !hiddenChartChannels.has(c.id));
          const toggleChartChannel = (cid: string) => {
            setHiddenChartChannels((prev) => {
              const next = toggleChannelInHiddenSet(prev, cid, measuredChartIds);
              if (!next.has(cid)) setChannelId(cid);
              return next;
            });
          };
          const soloChartChannel = (cid: string) => {
            setChannelId(cid);
            setHiddenChartChannels(soloChannelInHiddenSet(cid, measuredChartIds));
          };

          const isMultiCompare = visibleChartChannels.length >= 2;
          const soloCh = visibleChartChannels.length === 1 ? visibleChartChannels[0] : activeCh;
          const soloRes = resultsByCh[soloCh.id] || (result?.channel_id === soloCh.id ? result : null);
          const soloPlot = plotsByCh[soloCh.id];
          const soloOpp = session.channels.find(
            (c) => c.pair_key === soloCh.pair_key && c.id !== soloCh.id && c.side !== "center" && c.side !== "mono"
          );
          const soloOppPlot = soloOpp ? plotsByCh[soloOpp.id] : undefined;
          const cardResult = resultsByCh[activeCh.id] || soloRes || result;

          const compareSeries: AcousticChartSeries[] = isMultiCompare
            ? visibleChartChannels.flatMap((c): AcousticChartSeries[] => {
                const fam = familyById[c.id] || getSpeakerColorFamily(0);
                const r = resultsByCh[c.id];
                const p = plotsByCh[c.id]?.fr;
                const out: AcousticChartSeries[] = [];
                if (r) {
                  if (showRawCurve || !showAfterCurve) {
                    out.push({
                      id: `${c.id}_raw`,
                      label: `${c.label} (Raw)`,
                      color: fam.raw,
                      strokeWidth: 2.0,
                      opacity: showAfterCurve && r.predicted_db.length > 0 ? 0.68 : 1,
                      frequencies_hz: r.frequencies_hz,
                      magnitude_db: r.raw_db,
                    });
                  }
                  if (showAfterCurve && r.predicted_db.length > 0) {
                    out.push({
                      id: `${c.id}_est`,
                      label: `${c.label} (Estimated After-EQ)`,
                      color: fam.afterEq,
                      dashArray: "3 2",
                      strokeWidth: 1.35,
                      opacity: 0.92,
                      frequencies_hz: r.frequencies_hz,
                      magnitude_db: r.predicted_db,
                    });
                  }
                } else if (p && showRawCurve) {
                  out.push({
                    id: `${c.id}_raw`,
                    label: `${c.label} (Raw)`,
                    color: fam.raw,
                    strokeWidth: 2.0,
                    frequencies_hz: p.frequencies_hz,
                    magnitude_db: p.magnitude_db,
                  });
                }
                return out;
              })
            : [];
          const hpfVals = visibleChartChannels
            .map((c) => c.dsp_state.hpf_hz ?? c.min_safe_hz)
            .filter((v): v is number => v != null && v > 0);
          const lpfVals = visibleChartChannels
            .map((c) => c.dsp_state.lpf_hz)
            .filter((v): v is number => v != null && v > 0);
          const multiPassbandHz: [number | null, number | null] = [
            hpfVals.length > 0 ? Math.min(...hpfVals) : null,
            lpfVals.length > 0 && lpfVals.length === visibleChartChannels.length ? Math.max(...lpfVals) : null,
          ];

          const refRes =
            resultsByCh[activeCh.id] ||
            visibleChartChannels.map((c) => resultsByCh[c.id]).find(Boolean) ||
            result;

          const peqOverlays: AcousticChartPeqOverlay[] = showPeqFilters
            ? visibleChartChannels
                .map((c): AcousticChartPeqOverlay | null => {
                  const r = resultsByCh[c.id];
                  const activeBands = (r?.bands || []).filter((b) => b.change_status !== "removed");
                  const protHpf =
                    r?.protective_hpf_active && r?.protective_hpf_hz
                      ? {
                          enabled: true,
                          freq_hz: r.protective_hpf_hz,
                          slope_db: r.protective_hpf_slope_db || 24,
                        }
                      : session.protective_hpf_by_channel?.[c.id] || null;
                  const hasProt = Boolean(protHpf && protHpf.enabled !== false && protHpf.freq_hz > 0);
                  if (!r || (!activeBands.length && !hasProt)) return null;
                  const refCurve = r.pair_target_db?.length ? r.pair_target_db : r.target_db;
                  if (!refCurve?.length) return null;
                  const fam = familyById[c.id] || getSpeakerColorFamily(0);
                  return {
                    id: c.id,
                    label: c.label,
                    color: fam.netPeq,
                    bands: activeBands,
                    frequencies_hz: r.frequencies_hz,
                    reference_db: refCurve,
                    protectiveHpf: protHpf,
                  };
                })
                .filter((x): x is AcousticChartPeqOverlay => x !== null)
            : [];

          const soloFam = familyById[soloCh.id] || getSpeakerColorFamily(0);
          const solvedDspTabs: ManualDspChannelTab[] = session.channels
            .filter((c) => Boolean(resultsByCh[c.id]))
            .map((c) => ({
              id: c.id,
              label: c.label,
              color: familyById[c.id]?.raw || COMPARE_PALETTE[0],
              bandCount: resultsByCh[c.id].bands.filter((b) => b.change_status !== "removed").length,
            }));

          const chartControls = (
            <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.45rem" }}>
              <ChannelLegendBar
                items={legendItems}
                hiddenIds={hiddenChartChannels}
                onToggle={toggleChartChannel}
                onSolo={soloChartChannel}
                onShowAll={() => setHiddenChartChannels(new Set())}
              />

              <div className="row" style={{ gap: "0.65rem", flexWrap: "wrap", fontSize: "0.78rem" }}>
                <label className="row" style={{ gap: "0.25rem", cursor: "pointer" }}>
                  <input type="checkbox" checked={showRawCurve} onChange={(e) => setShowRawCurve(e.target.checked)} />
                  <span>Raw</span>
                </label>
                <label className="row" style={{ gap: "0.25rem", cursor: "pointer" }}>
                  <input type="checkbox" checked={showAfterCurve} onChange={(e) => setShowAfterCurve(e.target.checked)} />
                  <span>Estimated After-EQ</span>
                </label>
                <label className="row" style={{ gap: "0.25rem", cursor: "pointer" }}>
                  <input type="checkbox" checked={showTargetCurve} onChange={(e) => setShowTargetCurve(e.target.checked)} />
                  <span>Target</span>
                </label>
                <label
                  className="row"
                  style={{ gap: "0.25rem", cursor: "pointer" }}
                  title="Overlay each visible speaker's cumulative Net PEQ transfer curve centered around its target line"
                >
                  <input type="checkbox" checked={showPeqFilters} onChange={(e) => setShowPeqFilters(e.target.checked)} />
                  <span>PEQ Filters</span>
                </label>
                <label
                  className="row"
                  style={{ gap: "0.25rem", cursor: "pointer" }}
                  title="Show detected Null Masks & Reflection Spikes"
                >
                  <input
                    type="checkbox"
                    checked={showAnnotations}
                    onChange={(e) => setShowAnnotations(e.target.checked)}
                  />
                  <span>Annotations</span>
                </label>
                <label
                  className="row"
                  style={{ gap: "0.25rem", cursor: ambientPlot?.fr ? "pointer" : "not-allowed", opacity: ambientPlot?.fr ? 1 : 0.55 }}
                  title={
                    ambientPlot?.fr
                      ? "Overlay the saved cabin ambient noise floor to inspect SNR margin"
                      : "Capture Ambient Cabin Baseline in Step 2 to enable"
                  }
                >
                  <input
                    type="checkbox"
                    disabled={!ambientPlot?.fr}
                    checked={showAmbientFloor && Boolean(ambientPlot?.fr)}
                    onChange={(e) => setShowAmbientFloor(e.target.checked)}
                  />
                  <span>Ambient Floor</span>
                </label>
                {!isMultiCompare && soloOppPlot?.fr && soloOpp && soloPlot?.fr && (
                  <label className="row" style={{ gap: "0.35rem", cursor: "pointer" }}>
                    <input
                      type="checkbox"
                      checked={showOppositeDelta}
                      onChange={(e) => setShowOppositeDelta(e.target.checked)}
                    />
                    <span>L/R Delta vs {soloOpp.label}</span>
                  </label>
                )}
              </div>
            </div>
          );

          const isCarMode = session.tuning_mode !== "eq_only";
          const soloProt = session.protective_hpf_by_channel?.[soloCh.id];
          const soloRollHz =
            (soloProt?.enabled !== false ? soloProt?.freq_hz : null) ??
            soloRes?.detected_lf_rolloff_hz ??
            session.detected_lf_rolloff_by_channel?.[soloCh.id] ??
            null;
          const soloRollLabel =
            soloProt?.enabled !== false && soloProt?.freq_hz
              ? `HPF ${Math.round(soloProt.freq_hz)} Hz`
              : soloRollHz
              ? `LF ${Math.round(soloRollHz)} Hz`
              : undefined;

          return (
            <div style={{ display: "flex", flexDirection: "column", gap: "0.75rem" }}>
              {chartControls}

              {measuredChartChannels.length > 0 && visibleChartChannels.length === 0 ? (
                <AllHiddenChartPlaceholder
                  count={measuredChartChannels.length}
                  onShowAll={() => setHiddenChartChannels(new Set())}
                />
              ) : isMultiCompare && compareSeries.length > 0 ? (
                <AcousticChart
                  plot={null}
                  mode="fr"
                  series={compareSeries}
                  freqsOverrideHz={refRes ? refRes.frequencies_hz : preSolveChart?.freqs}
                  targetDb={
                    refRes
                      ? refRes.pair_target_db?.length
                        ? refRes.pair_target_db
                        : refRes.target_db
                      : preSolveChart?.targetDb
                  }
                  ambientPlot={ambientPlot}
                  passbandHz={multiPassbandHz}
                  showRaw={showRawCurve}
                  showPredicted={showAfterCurve}
                  showTarget={showTargetCurve}
                  showPeqFilters={showPeqFilters}
                  showAnnotations={showAnnotations}
                  showAmbient={showAmbientFloor}
                  showCabinModalGuide={isCarMode}
                  peqOverlays={peqOverlays}
                  enableInspector
                  inspectorControls={chartControls}
                />
              ) : soloRes ? (
                <AcousticChart
                  plot={null}
                  mode="fr"
                  freqsOverrideHz={soloRes.frequencies_hz}
                  rawOverrideDb={soloRes.raw_db}
                  targetDb={soloRes.pair_target_db?.length ? soloRes.pair_target_db : soloRes.target_db}
                  unshiftedTargetDb={soloRes.unshifted_target_db?.length ? soloRes.unshifted_target_db : undefined}
                  predictedDb={soloRes.predicted_db}
                  oppositeFr={
                    showOppositeDelta && soloOppPlot?.fr && soloOpp
                      ? {
                          frequencies_hz: soloOppPlot.fr.frequencies_hz,
                          magnitude_db: soloOppPlot.fr.magnitude_db,
                          label: soloOpp.label,
                        }
                      : null
                  }
                  nullMasks={soloRes.null_masks}
                  reflectionSpikes={soloRes.reflection_spikes}
                  ambientPlot={ambientPlot}
                  passbandHz={[soloCh.dsp_state.hpf_hz ?? null, soloCh.dsp_state.lpf_hz ?? null]}
                  rawColor={soloFam.raw}
                  predictedColor={soloFam.afterEq}
                  showRaw={showRawCurve}
                  showPredicted={showAfterCurve}
                  showTarget={showTargetCurve}
                  showPeqFilters={showPeqFilters}
                  showAnnotations={showAnnotations}
                  showAmbient={showAmbientFloor}
                  showCabinModalGuide={isCarMode}
                  rolloffMarkerHz={soloRollHz}
                  rolloffMarkerLabel={soloRollLabel}
                  peqOverlays={peqOverlays}
                  titleOverride={`${soloCh.label} — Solve EQ`}
                  enableInspector
                  inspectorControls={chartControls}
                />
              ) : soloPlot?.fr ? (
                <AcousticChart
                  plot={soloPlot}
                  mode="fr"
                  ambientPlot={ambientPlot}
                  passbandHz={[soloCh.dsp_state.hpf_hz ?? null, soloCh.dsp_state.lpf_hz ?? null]}
                  rawColor={soloFam.raw}
                  showRaw={showRawCurve}
                  showPredicted={false}
                  showTarget={false}
                  showAmbient={showAmbientFloor}
                  showCabinModalGuide={isCarMode}
                  rolloffMarkerHz={soloRollHz}
                  rolloffMarkerLabel={soloRollLabel}
                  titleOverride={`${soloCh.label} — Measured MMM`}
                  enableInspector
                  inspectorControls={chartControls}
                />
              ) : preSolveChart ? (
                <AcousticChart
                  plot={null}
                  mode="fr"
                  freqsOverrideHz={preSolveChart.freqs}
                  rawOverrideDb={preSolveChart.raw}
                  targetDb={preSolveChart.targetDb}
                  unshiftedTargetDb={preSolveChart.unshiftedTargetDb}
                  oppositeFr={
                    showOppositeDelta && oppositePlot?.fr && oppositeCh && preSolveChart.raw
                      ? {
                          frequencies_hz: oppositePlot.fr.frequencies_hz,
                          magnitude_db: oppositePlot.fr.magnitude_db,
                          label: oppositeCh.label,
                        }
                      : null
                  }
                  ambientPlot={ambientPlot}
                  passbandHz={[activeCh.dsp_state.hpf_hz ?? null, activeCh.dsp_state.lpf_hz ?? null]}
                  showRaw={showRawCurve}
                  showPredicted={showAfterCurve}
                  showTarget={showTargetCurve}
                  showAmbient={showAmbientFloor}
                  showCabinModalGuide={isCarMode}
                  titleOverride={`${activeCh.label} — Solve EQ`}
                  enableInspector
                  inspectorControls={chartControls}
                />
              ) : null}

              <HeadroomBar
                sessionId={session.session_id}
                headroom={headroom}
                onHeadroomUpdate={setHeadroom}
                onSessionUpdate={onSessionUpdate}
                onSwitchToCutOnly={() => {
                  setCutOnlyNotice(
                    "Switched to Cut-Only Mode (<= 0 dB) and re-solved all speakers so no preamp or level trim is required."
                  );
                  void requestEqSolve({ cutOnly: true });
                }}
              />

              {cardResult && (
                <>
                  <DetailFlap
                    summary="Detected Nulls & Reflection Spikes"
                    badge={`${cardResult.null_masks.length} nulls · ${cardResult.reflection_spikes.length} spikes`}
                  >
                    <div className="grid-2">
                      <div>
                        <h3>Masked Cancellation Nulls ({cardResult.null_masks.length})</h3>
                        {cardResult.null_masks.length === 0 ? (
                          <p className="muted">None detected.</p>
                        ) : (
                          cardResult.null_masks.map((n, i) => (
                            <div key={i} className="muted" style={{ fontSize: "0.82rem", marginTop: "0.25rem" }}>
                              <span className="badge warn">
                                {n.low_hz}–{n.high_hz} Hz
                              </span>{" "}
                              {n.reason}
                            </div>
                          ))
                        )}
                      </div>
                      <div>
                        <h3>Surgical Reflection Spikes ({cardResult.reflection_spikes.length})</h3>
                        {cardResult.reflection_spikes.length === 0 ? (
                          <p className="muted">None detected.</p>
                        ) : (
                          cardResult.reflection_spikes.map((s, i) => (
                            <div key={i} className="muted" style={{ fontSize: "0.82rem", marginTop: "0.25rem" }}>
                              <span className="badge ok">{s.freq_hz} Hz</span> {s.reason}
                            </div>
                          ))
                        )}
                      </div>
                    </div>
                  </DetailFlap>

                  {(() => {
                    const hrCh = headroom?.channels.find((c) => c.channel_id === cardResult.channel_id);
                    const chPeqPeak =
                      hrCh?.peq_peak_db ?? cardResult.bands.reduce((mx, b) => Math.max(mx, b.gain_db), 0);
                    const reqPreamp =
                      headroom && !headroom.safe && headroom.recommended_uniform_trim_db < -0.1
                        ? Math.round(((hrCh?.channel_gain_db ?? 0) + headroom.recommended_uniform_trim_db) * 10) / 10
                        : hrCh && hrCh.net_peak_db > 0.1
                        ? -Math.ceil(hrCh.net_peak_db * 10) / 10
                        : hrCh && hrCh.channel_gain_db < -0.05 && chPeqPeak > 0.1
                        ? hrCh.channel_gain_db
                        : null;
                    const activeBandCount = cardResult.bands.filter((b) => b.change_status !== "removed").length;
                    return (
                      <ManualDspCard
                        card={cardResult.dsp_card}
                        channelTabs={solvedDspTabs}
                        activeChannelId={cardResult.channel_id}
                        onSelectChannel={(cid) => setChannelId(cid)}
                        requiredPreampDb={reqPreamp}
                        peqPeakDb={chPeqPeak}
                        cutOnly={cutOnly}
                        onSwitchToCutOnly={() => {
                          setCutOnlyNotice(
                            "Switched to Cut-Only Mode (<= 0 dB) and re-solved all speakers so no preamp or level trim is required."
                          );
                          void requestEqSolve({ cutOnly: true });
                        }}
                        collapsible
                        defaultOpen={false}
                        collapsedSummary={`Manual DSP: PEQ Filters (${activeBandCount} bands)`}
                      />
                    );
                  })()}
                </>
              )}
            </div>
          );
        })()}

        {!(result || preSolveChart || Object.keys(plotsByCh).length > 0) && (
          <HeadroomBar
            sessionId={session.session_id}
            headroom={headroom}
            onHeadroomUpdate={setHeadroom}
            onSessionUpdate={onSessionUpdate}
            onSwitchToCutOnly={() => {
              setCutOnlyNotice(
                "Switched to Cut-Only Mode (<= 0 dB) and re-solved all speakers so no preamp or level trim is required."
              );
              void requestEqSolve({ cutOnly: true });
            }}
          />
        )}

        <div className="step-footer">
          <div className="step-footer-actions">
            <button
              type="button"
              className="btn"
              onClick={() => {
                setResultsByCh({});
                setBatchSummary(null);
                setEqPassNum((p) => p + 1);
              }}
            >
              Pass 2 / Iterate EQ
            </button>
            <button className="btn primary" onClick={onNext}>
              Continue to Step 8 →
            </button>
          </div>
        </div>
      </StepShell>
    </>
  );
}
