import { ChangeEvent, useEffect, useRef, useState } from "react";
import {
  api,
  isRewNotRunningError,
  RewDetectionStatus,
  SolveEqResponse,
  SystemHeadroomPlan,
  TargetCurveSpec,
  TracePlotData,
  TraceRecord,
  TuningSession,
} from "../api/client";
import { AcousticChart, AcousticChartPeqOverlay, AcousticChartSeries } from "../components/AcousticChart";
import { AllHiddenChartPlaceholder, ChannelLegendBar } from "../components/ChannelLegendBar";
import { DetailFlap } from "../components/Disclosure";
import { EqOnlyExportPanel } from "../components/EqOnlyExportPanel";
import { HeadroomBar } from "../components/HeadroomBar";
import { ManualDspCard, ManualDspChannelTab } from "../components/ManualDspCard";
import { MaxBandsControl } from "../components/MaxBandsControl";
import { PreampTrimBadge } from "../components/PreampTrimBadge";
import { RewOfflineBanner } from "../components/RewOfflineBanner";
import { StepShell } from "../components/StepShell";
import { SweepLevelBanner } from "../components/SweepLevelBanner";
import { soloChannelInHiddenSet, toggleChannelInHiddenSet } from "../utils/channelVisibility";
import { defaultMaxPeqBandsForSession, getSpeakerColorFamily, OKABE_ITO_COLORS, SpeakerColorFamily } from "../utils/peqCurves";
import { Step1HardwareSetup } from "./Step1HardwareSetup";

const COMPARE_COLORS = OKABE_ITO_COLORS;

interface Props {
  step: 0 | 1 | 2 | 3 | 4 | 5;
  session: TuningSession;
  useMock: boolean;
  rewStatus?: RewDetectionStatus | null;
  onRewStatusChange?: (s: RewDetectionStatus) => void;
  onSessionUpdate: (s: TuningSession) => void;
  onStepChange: (nextStep: 0 | 1 | 2 | 3 | 4 | 5) => void;
}

export function EqOnlyWorkflow({
  step,
  session,
  useMock,
  rewStatus,
  onRewStatusChange,
  onSessionUpdate,
  onStepChange,
}: Props) {
  const [err, setErr] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [rewOfflineErr, setRewOfflineErr] = useState(false);

  // Step 1: Room Noise Floor
  const [ambientTrace, setAmbientTrace] = useState<TraceRecord | null>(null);
  const [ambientPlot, setAmbientPlot] = useState<TracePlotData | null>(null);
  const [capturingAmbient, setCapturingAmbient] = useState(false);

  // Step 2: Target & Topology
  const [targets, setTargets] = useState<TargetCurveSpec[]>([]);
  const [selectedCurveId, setSelectedCurveId] = useState(session.selected_target_curve_id);
  const [maxBoostDb, setMaxBoostDb] = useState(session.max_boost_db);
  const [preset, setPreset] = useState(session.topology_preset);
  const customTargetRef = useRef<HTMLInputElement | null>(null);

  // Step 3: Current Crossovers
  const [xoEdits, setXoEdits] = useState<Record<string, { hpf: string; lpf: string }>>({});

  // Step 4: Measure & Iterative PEQ Loop
  const [mmmTraces, setMmmTraces] = useState<TraceRecord[]>([]);
  const [plotsByCh, setPlotsByCh] = useState<Record<string, TracePlotData>>({});
  const [resultsByCh, setResultsByCh] = useState<Record<string, SolveEqResponse>>({});
  const [hiddenChartChannels, setHiddenChartChannels] = useState<Set<string>>(() => new Set());
  const [focusedChartCh, setFocusedChartCh] = useState<string>(session.channels[0]?.id || "");
  const [showRaw, setShowRaw] = useState<boolean>(true);
  const [showPredicted, setShowPredicted] = useState<boolean>(true);
  const [showTarget, setShowTarget] = useState<boolean>(true);
  const [showPeqFilters, setShowPeqFilters] = useState<boolean>(false);
  const [showAnnotations, setShowAnnotations] = useState<boolean>(false);
  const [showAmbientFloor, setShowAmbientFloor] = useState<boolean>(false);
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
  const [headroom, setHeadroom] = useState<SystemHeadroomPlan | null>(null);
  const [appendRefinement, setAppendRefinement] = useState<boolean>(false);
  const [measuringId, setMeasuringId] = useState<string | null>(null);
  const [solvingId, setSolvingId] = useState<string | null>(null);
  const [removingId, setRemovingId] = useState<string | null>(null);
  const [removingAll, setRemovingAll] = useState<boolean>(false);
  const [activeEq, setActiveEq] = useState<SolveEqResponse | null>(null);
  const [sweepAlert, setSweepAlert] = useState<{ warning: string; action: "turn_up" | "turn_down" | null } | null>(
    null
  );
  const peqUploadRef = useRef<HTMLInputElement | null>(null);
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
  const [peqUploadChId, setPeqUploadChId] = useState<string>(session.channels[0]?.id || "");

  const channelSig = session.channels.map((c) => c.id).join(",");

  const loadTraces = async () => {
    try {
      const all = await api.listTraces(session.session_id);
      const amb = all.filter((t) => t.stage === "ambient_baseline").pop() || null;
      setAmbientTrace(amb);
      if (amb) {
        try {
          setAmbientPlot(await api.getTracePlot(session.session_id, amb.trace_id));
        } catch {
          // ignore plot fetch failure
        }
      } else {
        setAmbientPlot(null);
      }
      const mmmList = all.filter((t) => t.stage === "mmm_eq");
      setMmmTraces(mmmList);
      const validIds = new Set(session.channels.map((c) => c.id));
      const latestByCh: Record<string, string> = {};
      for (const tr of mmmList) {
        if (tr.channel_id && validIds.has(tr.channel_id)) {
          latestByCh[tr.channel_id] = tr.trace_id;
        }
      }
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
    } catch {
      // keep existing local traces on transient reload failure
    }
  };

  useEffect(() => {
    solveSeqRef.current += 1;
    queuedSolveRef.current = null;
    setResultsByCh({});
    setPlotsByCh({});
    setActiveEq(null);
    setHeadroom(null);
    setCutOnlyNotice(null);
    setHiddenChartChannels(new Set());
    setMaxBands(defaultMaxPeqBandsForSession(session));
    setTargetLevelOffsetDb(session.target_level_offset_db ?? null);
    setCutOnly(Boolean(session.cut_only));
    setRolloffProtection(session.rolloff_protection ?? true);
    setProtectiveHpfEnabled(session.protective_hpf_enabled ?? true);
    setProtectiveHpfHz(session.protective_hpf_hz ?? null);
    setProtectiveHpfSlopeDb(session.protective_hpf_slope_db || 12);
    setFocusedChartCh((prev) =>
      session.channels.some((c) => c.id === prev) ? prev : session.channels[0]?.id || ""
    );
    void loadTraces();
    api.getTargets().then(setTargets).catch(() => {});
    api.getHeadroom(session.session_id).then(setHeadroom).catch(() => {});
  }, [session.session_id, session.tuning_mode, channelSig]);

  useEffect(() => {
    setSelectedCurveId(session.selected_target_curve_id);
    setMaxBoostDb(session.max_boost_db);
    setPreset(session.topology_preset);
    const nextXo: Record<string, { hpf: string; lpf: string }> = {};
    for (const ch of session.channels) {
      nextXo[ch.id] = {
        hpf: ch.dsp_state.hpf_hz != null ? String(ch.dsp_state.hpf_hz) : "",
        lpf: ch.dsp_state.lpf_hz != null ? String(ch.dsp_state.lpf_hz) : "",
      };
    }
    setXoEdits(nextXo);
    if (!session.channels.some((c) => c.id === peqUploadChId)) {
      setPeqUploadChId(session.channels[0]?.id || "");
    }
  }, [session]);

  const handleCaptureAmbient = async () => {
    setErr(null);
    setRewOfflineErr(false);
    setCapturingAmbient(true);
    try {
      const res = await api.measureAmbient(session.session_id, {
        duration_s: 4.0,
        averages: 16,
        use_mock: useMock,
      });
      await loadTraces();
      setAmbientPlot(await api.getTracePlot(session.session_id, res.trace.trace_id));
      const sessions = await api.listSessions();
      const refreshed = sessions.find((s) => s.session_id === session.session_id);
      if (refreshed) {
        const done = refreshed.completed_steps.includes(1)
          ? refreshed.completed_steps
          : [...refreshed.completed_steps, 1];
        const saved = await api.updateSession(session.session_id, { completed_steps: done });
        onSessionUpdate(saved);
      }
    } catch (ex) {
      if (isRewNotRunningError(ex)) {
        setRewOfflineErr(true);
      } else {
        setErr(ex instanceof Error ? ex.message : String(ex));
      }
    } finally {
      setCapturingAmbient(false);
    }
  };

  const handleSaveTargetAndTopology = async () => {
    setErr(null);
    setStatusMsg(null);
    try {
      let updated = session;
      if (preset !== session.topology_preset) {
        updated = await api.updateTopology(session.session_id, {
          topology_preset: preset,
          dsp_mode: session.dsp_mode,
          input_device: session.input_device,
          output_device: session.output_device,
        });
      }
      updated = await api.updateTargetCurve(session.session_id, selectedCurveId, maxBoostDb);
      if (!updated.completed_steps.includes(2)) {
        updated = await api.updateSession(session.session_id, {
          completed_steps: [...updated.completed_steps, 2],
          current_step: Math.max(updated.current_step, 3),
        });
      }
      onSessionUpdate(updated);
      onStepChange(3);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const handleImportCustomTarget = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setErr(null);
    try {
      const content = await file.text();
      const res = await api.importTargetCurve(session.session_id, file.name, content, file.name);
      setTargets((prev) => [...prev.filter((c) => c.id !== res.curve.id), res.curve]);
      setSelectedCurveId(res.curve.id);
      onSessionUpdate(res.session);
      setStatusMsg(`Imported custom target "${res.curve.name}".`);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      if (customTargetRef.current) customTargetRef.current.value = "";
    }
  };

  const handleSaveCrossovers = async (skip = false) => {
    setErr(null);
    try {
      let updated = session;
      if (!skip) {
        const items = session.channels.map((ch) => {
          const ed = xoEdits[ch.id] || { hpf: "", lpf: "" };
          const hpfNum = ed.hpf.trim() ? Number(ed.hpf) : null;
          const lpfNum = ed.lpf.trim() ? Number(ed.lpf) : null;
          return {
            channel_id: ch.id,
            hpf_hz: hpfNum,
            hpf_slope_db: hpfNum ? ch.dsp_state.hpf_slope_db || 24 : 0,
            lpf_hz: lpfNum,
            lpf_slope_db: lpfNum ? ch.dsp_state.lpf_slope_db || 24 : 0,
          };
        });
        updated = await api.saveBaselineDsp(session.session_id, items, false);
      }
      if (!updated.completed_steps.includes(3)) {
        updated = await api.updateSession(session.session_id, {
          completed_steps: [...updated.completed_steps, 3],
          current_step: 4,
        });
      }
      onSessionUpdate(updated);
      onStepChange(4);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    }
  };

  const handleMeasureChannel = async (channelId: string): Promise<boolean> => {
    setErr(null);
    setRewOfflineErr(false);
    setSweepAlert(null);
    setMeasuringId(channelId);
    try {
      const res = await api.measureMmm(session.session_id, {
        channel_id: channelId,
        duration_s: 6.0,
        averages: 30,
        use_mock: useMock,
      });
      if (res.sweep_level_warning) {
        setSweepAlert({
          warning: res.sweep_level_warning,
          action: res.recommended_volume_action ?? null,
        });
      }
      await loadTraces();
      return true;
    } catch (ex) {
      if (isRewNotRunningError(ex)) {
        setRewOfflineErr(true);
      } else {
        setErr(ex instanceof Error ? ex.message : String(ex));
      }
      return false;
    } finally {
      setMeasuringId(null);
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
    const nextRolloffProt =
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
    setRolloffProtection(nextRolloffProt);
    setProtectiveHpfEnabled(nextProtEnabled);
    setProtectiveHpfHz(nextProtHz);
    setProtectiveHpfSlopeDb(nextProtSlope);

    const hasTraces = mmmTraces.length > 0 || Object.keys(resultsByCh).length > 0;
    if (!hasTraces) {
      try {
        const upd = await api.updateSession(session.session_id, {
          max_peq_bands_per_channel: nextMaxBands,
          target_level_offset_db: nextTargetOffset,
          cut_only: nextCutOnly,
          rolloff_protection: nextRolloffProt,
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
        rolloffProtection: nextRolloffProt,
        protectiveHpfEnabled: nextProtEnabled,
        protectiveHpfHz: nextProtHz,
        protectiveHpfSlopeDb: nextProtSlope,
      };
      return;
    }
    const seq = ++solveSeqRef.current;
    solvingRef.current = true;
    setErr(null);
    setSolvingId("all");
    try {
      const allRes = await api.solveAllEq(session.session_id, {
        target_curve_id: selectedCurveId,
        max_boost_db: maxBoostDb,
        max_bands: nextMaxBands,
        target_level_offset_db: nextTargetOffset,
        cut_only: nextCutOnly,
        rolloff_protection: nextRolloffProt,
        protective_hpf_enabled: nextProtEnabled,
        protective_hpf_hz: nextProtHz,
        protective_hpf_slope_db: nextProtSlope,
        refine_in_place: false,
      });
      if (seq !== solveSeqRef.current) return;
      onSessionUpdate(allRes.session);
      if (allRes.headroom) setHeadroom(allRes.headroom);
      setResultsByCh((prev) => {
        const nextMap: Record<string, SolveEqResponse> = { ...prev };
        for (const item of allRes.results) nextMap[item.channel_id] = item;
        return nextMap;
      });
      if (allRes.results.length > 0) {
        const focusedItem = allRes.results.find((r) => r.channel_id === focusedChartCh) || allRes.results[0];
        setActiveEq(focusedItem);
      }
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
        setSolvingId(null);
      }
    }
  };

  const handleSolveChannel = async (channelId: string, budgetOverride?: number, refineInPlace = true) => {
    const effBudget = budgetOverride ?? maxBands;
    const seq = ++solveSeqRef.current;
    solvingRef.current = true;
    setErr(null);
    setSolvingId(channelId);
    try {
      const res = await api.solveEq(session.session_id, {
        channel_id: channelId,
        target_curve_id: selectedCurveId,
        max_boost_db: maxBoostDb,
        max_bands: effBudget,
        target_level_offset_db: targetLevelOffsetDb,
        cut_only: cutOnly,
        rolloff_protection: rolloffProtection,
        protective_hpf_enabled: protectiveHpfEnabled,
        protective_hpf_hz: protectiveHpfHz,
        protective_hpf_slope_db: protectiveHpfSlopeDb,
        refine_in_place: refineInPlace,
      });
      if (seq !== solveSeqRef.current) return;
      setResultsByCh((prev) => ({ ...prev, [channelId]: res }));
      setFocusedChartCh(channelId);
      setHiddenChartChannels((prev) => {
        if (!prev.has(channelId)) return prev;
        const next = new Set(prev);
        next.delete(channelId);
        return next;
      });
      if (res.headroom) setHeadroom(res.headroom);
      setActiveEq(res);
      onSessionUpdate(res.session);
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
        setSolvingId(null);
      }
    }
  };

  const handleRemoveChannelMeasurements = async (channelId: string) => {
    setRemovingId(channelId);
    setErr(null);
    setStatusMsg(null);
    try {
      const res = await api.resetChannelMmmTraces(session.session_id, channelId, false);
      setMmmTraces((prev) => prev.filter((t) => t.channel_id !== channelId));
      setPlotsByCh((prev) => {
        const next = { ...prev };
        delete next[channelId];
        return next;
      });
      const nextResults = { ...resultsByCh };
      delete nextResults[channelId];
      setResultsByCh(nextResults);
      const remainingIds = Object.keys(nextResults);
      if (activeEq?.channel_id === channelId) {
        setActiveEq(remainingIds.length > 0 ? nextResults[remainingIds[0]] : null);
      }
      if (focusedChartCh === channelId) {
        setFocusedChartCh(remainingIds[0] || session.channels.find((c) => c.id !== channelId)?.id || "");
      }
      onSessionUpdate(res.session);
      const anyBandsLeft = Object.values(res.session.peq_bands_by_channel || {}).some(
        (b) => Array.isArray(b) && b.some((band) => band.change_status !== "removed")
      );
      if (anyBandsLeft) {
        if (res.headroom) {
          setHeadroom(res.headroom);
        } else {
          try {
            setHeadroom(await api.getHeadroom(session.session_id));
          } catch {
            setHeadroom(null);
          }
        }
      } else {
        setHeadroom(null);
      }
      const chLabel = session.channels.find((c) => c.id === channelId)?.label || channelId;
      setStatusMsg(`Removed saved measurements for ${chLabel} — ready for fresh captures.`);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setRemovingId(null);
    }
  };

  const handleRemoveAllMeasurements = async () => {
    setRemovingAll(true);
    setErr(null);
    setStatusMsg(null);
    try {
      let latestSession = session;
      for (const ch of session.channels) {
        const hasM = mmmTraces.some((t) => t.channel_id === ch.id);
        const hasB = (session.peq_bands_by_channel?.[ch.id] || []).length > 0;
        if (hasM || hasB) {
          const res = await api.resetChannelMmmTraces(session.session_id, ch.id, false);
          latestSession = res.session;
        }
      }
      setMmmTraces([]);
      setPlotsByCh({});
      setResultsByCh({});
      setActiveEq(null);
      setHeadroom(null);
      setHiddenChartChannels(new Set());
      onSessionUpdate(latestSession);
      setStatusMsg("Removed all saved measurements — ready for fresh captures.");
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      setRemovingAll(false);
    }
  };

  const handleRemeasureAndRefine = async () => {
    setErr(null);
    setRewOfflineErr(false);
    if (!useMock) {
      try {
        const rew = await api.getRewStatus();
        onRewStatusChange?.(rew);
        if (!rew.api_reachable) {
          setRewOfflineErr(true);
          setStatusMsg(null);
          return;
        }
      } catch (ex) {
        if (isRewNotRunningError(ex)) {
          setRewOfflineErr(true);
        } else {
          setErr(ex instanceof Error ? ex.message : String(ex));
        }
        setStatusMsg(null);
        return;
      }
    }

    setActiveEq(null);
    const hasExistingBands = Object.values(session.peq_bands_by_channel || {}).some(
      (b) => Array.isArray(b) && b.length > 0
    );
    setStatusMsg(
      hasExistingBands
        ? appendRefinement
          ? "Measuring fresh room passes & appending additive refinement PEQ..."
          : "Measuring fresh room passes & refining PEQ bands in place within budget..."
        : "Measuring fresh room passes & solving Pass 1 PEQ against your target..."
    );
    let lastResetSession: TuningSession | null = null;
    try {
      for (const ch of session.channels) {
        const resetRes = await api.resetChannelMmmTraces(session.session_id, ch.id, hasExistingBands);
        lastResetSession = resetRes.session;
        setMmmTraces((prev) => prev.filter((t) => t.channel_id !== ch.id));
        setPlotsByCh((prev) => {
          const next = { ...prev };
          delete next[ch.id];
          return next;
        });
        const measuredOk = await handleMeasureChannel(ch.id);
        if (!measuredOk) {
          if (lastResetSession) onSessionUpdate(lastResetSession);
          setStatusMsg(null);
          return;
        }
      }
      setSolvingId("all");
      const allRes = await api.solveAllEq(session.session_id, {
        target_curve_id: selectedCurveId,
        max_boost_db: maxBoostDb,
        max_bands: maxBands,
        target_level_offset_db: targetLevelOffsetDb,
        cut_only: cutOnly,
        rolloff_protection: rolloffProtection,
        protective_hpf_enabled: protectiveHpfEnabled,
        protective_hpf_hz: protectiveHpfHz,
        protective_hpf_slope_db: protectiveHpfSlopeDb,
        refine_in_place: hasExistingBands && !appendRefinement,
        append_refinement: hasExistingBands && appendRefinement,
      });
      onSessionUpdate(allRes.session);
      if (allRes.headroom) setHeadroom(allRes.headroom);
      const nextResults: Record<string, SolveEqResponse> = {};
      for (const item of allRes.results) {
        nextResults[item.channel_id] = item;
      }
      setResultsByCh(nextResults);
      setHiddenChartChannels(new Set());
      if (allRes.results.length > 0) {
        setActiveEq(allRes.results[0]);
        setFocusedChartCh((prev) => (nextResults[prev] ? prev : allRes.results[0].channel_id));
      }
      setStatusMsg(
        hasExistingBands
          ? appendRefinement
            ? "Pass 2 Solved (additive pass stacked onto Pass 1)"
            : "Pass 2 Solved (building on Pass 1)"
          : "Pass 1 complete — open Step 05 Export to save/apply, then click Re-measure & Refine EQ to run Pass 2."
      );
    } catch (ex) {
      if (lastResetSession) onSessionUpdate(lastResetSession);
      if (isRewNotRunningError(ex)) {
        setRewOfflineErr(true);
      } else {
        setErr(ex instanceof Error ? ex.message : String(ex));
      }
      setStatusMsg(null);
    } finally {
      setSolvingId(null);
    }
  };

  const handleImportExistingPeq = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file || !peqUploadChId) return;
    setErr(null);
    try {
      const content = await file.text();
      const updated = await api.importChannelPeq(session.session_id, peqUploadChId, file.name, content);
      onSessionUpdate(updated);
      setStatusMsg(`Imported existing PEQ profile for ${peqUploadChId}.`);
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : String(ex));
    } finally {
      if (peqUploadRef.current) peqUploadRef.current.value = "";
    }
  };

  const submodeLabel = session.eq_only_submode === "iterate" ? "Iterate Existing EQ" : "Fresh EQ";
  const bannerOffline = (
    <RewOfflineBanner
      visible={(!useMock && Boolean(rewStatus && !rewStatus.api_reachable)) || rewOfflineErr}
      onLaunched={(st) => {
        setRewOfflineErr(false);
        onRewStatusChange?.(st);
      }}
    />
  );

  if (step === 0) {
    return (
      <Step1HardwareSetup
        eqOnlyMode
        session={session}
        rewStatus={rewStatus ?? null}
        onRewStatusChange={(st) => onRewStatusChange?.(st)}
        onSessionUpdate={onSessionUpdate}
        onNext={() => onStepChange(1)}
      />
    );
  }

  if (step === 1) {
    return (
      <StepShell
        step={1}
        title="EQ Only · Step 1: Room Noise Floor"
        subtitle="Capture your silent room noise floor first so PEQ measurements verify clean signal-to-noise ratio."
        stepTitle="Room Noise Floor"
        tags={[
          { label: `EQ Only · ${submodeLabel}`, tone: "info", tooltip: "4-step streamlined EQ-only workflow." },
          { label: "Mute Speakers", tone: "warn", tooltip: "Turn off or mute all audio so REW measures the room noise floor cleanly." },
        ]}
        guideContent={
          <p style={{ margin: 0, fontSize: "0.84rem" }}>
            Silence fans and mute all speakers, then capture a short room-only noise floor so UTT verifies clean
            signal-to-noise ratio when measuring EQ sweeps.
          </p>
        }
      >
        {bannerOffline}
        {err && <div className="banner danger">{err}</div>}

        <div className="ch-row">
          <div className="row" style={{ gap: "0.5rem" }}>
            <strong>Room Ambient Noise Floor</strong>
            {ambientTrace && (
              <span className="badge ok">
                {session.ambient_noise_floor_db != null ? `${session.ambient_noise_floor_db.toFixed(1)} dB` : "Captured"}
              </span>
            )}
          </div>
          <button
            type="button"
            className={`btn ${ambientTrace ? "" : "primary"}`}
            disabled={capturingAmbient}
            onClick={handleCaptureAmbient}
          >
            {capturingAmbient ? "Listening..." : ambientTrace ? "Re-capture Noise Floor" : "Capture Room Noise Floor"}
          </button>
        </div>

        {ambientPlot && <AcousticChart plot={null} ambientPlot={ambientPlot} mode="snr" enableInspector />}

        <div className="step-footer">
          <button type="button" className="btn" onClick={() => onStepChange(0)}>
            ← Back to Setup
          </button>
          <button type="button" className="btn primary" onClick={() => onStepChange(2)}>
            Continue to Step 2 · Target &amp; Topology →
          </button>
        </div>
      </StepShell>
    );
  }

  if (step === 2) {
    return (
      <StepShell
        step={2}
        title="EQ Only · Step 2: Target Curve & System Topology"
        subtitle="Pick your target response (Flat / Studio Monitor, Harman, or house contour) and speaker layout."
        stepTitle="Target & Topology"
        tags={[{ label: `EQ Only · ${submodeLabel}`, tone: "info", tooltip: "Choose your target curve and speaker layout." }]}
        guideContent={
          <p style={{ margin: 0, fontSize: "0.84rem" }}>
            Select 2.0 Full-Range, 2.1, or a multi-way layout along with your preferred target contour (such as Flat /
            Studio Monitor or Harman).
          </p>
        }
      >
        {err && <div className="banner danger">{err}</div>}
        {statusMsg && <div className="banner info">{statusMsg}</div>}

        <div className="grid-2">
          <label className="field">
            System Topology
            <select value={preset} onChange={(e) => setPreset(e.target.value)}>
              <option value="stereo_2_0">2.0 Full-Range (Left + Right)</option>
              <option value="stereo_2_1">2.1 (Left + Right + Subwoofer)</option>
              <option value="2way_front_sub">2-Way Active Front + Sub (5 ch)</option>
              <option value="3way_front_sub">3-Way Active Front + Sub (7 ch)</option>
              <option value="2way_front">2-Way Active Front Only (4 ch)</option>
            </select>
          </label>

          <label className="field">
            EQ Workflow Sub-Mode
            <select
              value={session.eq_only_submode || "fresh"}
              onChange={async (e) => {
                const sub = e.target.value as "fresh" | "iterate";
                const updated = await api.updateSession(session.session_id, { eq_only_submode: sub });
                onSessionUpdate(updated);
              }}
            >
              <option value="fresh">Fresh — Blank EQ</option>
              <option value="iterate">Iterate — Refine Existing EQ Profile</option>
            </select>
          </label>
        </div>

        <div className="grid-2">
          <label className="field">
            Target Curve
            <select value={selectedCurveId} onChange={(e) => setSelectedCurveId(e.target.value)}>
              {targets.map((c) => (
                <option key={c.id} value={c.id}>
                  #{c.rank} · {c.name}
                </option>
              ))}
            </select>
          </label>

          <label className="field">
            Max PEQ Boost Cap (dB)
            <input
              type="number"
              min={0}
              max={6}
              step={0.5}
              value={maxBoostDb}
              onChange={(e) => setMaxBoostDb(Number(e.target.value))}
            />
          </label>
        </div>

        <div className="row" style={{ gap: "0.45rem" }}>
          <input
            ref={customTargetRef}
            type="file"
            accept=".txt,.cal"
            style={{ display: "none" }}
            onChange={handleImportCustomTarget}
          />
          <button type="button" className="btn sm" onClick={() => customTargetRef.current?.click()}>
            Import Custom Target (.txt)
          </button>
        </div>

        {targets.length > 0 && (
          <AcousticChart plot={null} mode="target_compare" targetCurves={targets} selectedCurveId={selectedCurveId} />
        )}

        <div className="step-footer">
          <button type="button" className="btn" onClick={() => onStepChange(1)}>
            ← Back
          </button>
          <button type="button" className="btn primary" onClick={handleSaveTargetAndTopology}>
            Save &amp; Continue to Step 3 →
          </button>
        </div>
      </StepShell>
    );
  }

  if (step === 3) {
    const isFullRange20 = session.topology_preset === "stereo_2_0";
    return (
      <StepShell
        step={3}
        title="EQ Only · Step 3: Current Crossover Points"
        subtitle="Enter any existing HPF/LPF frequencies so PEQ cuts and shelves respect driver handoffs without boosting below cutoff."
        stepTitle="Current Crossovers"
        tags={[{ label: `EQ Only · ${submodeLabel}`, tone: "info", tooltip: "PEQ solver respects your entered HPF/LPF cutoffs." }]}
        guideContent={
          <p style={{ margin: 0, fontSize: "0.84rem" }}>
            Enter any high-pass or low-pass crossover frequencies already active in your amp/DSP so EQ filters do not
            boost below your speakers&apos; roll-off. Skip directly if running 2.0 Full-Range.
          </p>
        }
      >
        {err && <div className="banner danger">{err}</div>}

        {isFullRange20 ? (
          <div className="banner info" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.5rem" }}>
            <span>
              <strong>2.0 Full-Range Selected:</strong> No active crossover split required — you can skip directly to EQ
              measurement.
            </span>
            <button type="button" className="btn sm primary" onClick={() => handleSaveCrossovers(true)}>
              Skip — Full-Range 2.0 →
            </button>
          </div>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem" }}>
            {session.channels.map((ch) => {
              const ed = xoEdits[ch.id] || { hpf: "", lpf: "" };
              return (
                <div key={ch.id} className="ch-row">
                  <strong>{ch.label}</strong>
                  <div className="row" style={{ gap: "0.55rem" }}>
                    <label className="row" style={{ gap: "0.25rem", fontSize: "0.78rem", color: "var(--text-muted)" }}>
                      <span>HPF (Hz)</span>
                      <input
                        type="number"
                        placeholder="Bypass"
                        value={ed.hpf}
                        onChange={(e) => setXoEdits({ ...xoEdits, [ch.id]: { ...ed, hpf: e.target.value } })}
                        style={{ width: "80px" }}
                      />
                    </label>
                    <label className="row" style={{ gap: "0.25rem", fontSize: "0.78rem", color: "var(--text-muted)" }}>
                      <span>LPF (Hz)</span>
                      <input
                        type="number"
                        placeholder="Bypass"
                        value={ed.lpf}
                        onChange={(e) => setXoEdits({ ...xoEdits, [ch.id]: { ...ed, lpf: e.target.value } })}
                        style={{ width: "80px" }}
                      />
                    </label>
                  </div>
                </div>
              );
            })}
          </div>
        )}

        <div className="step-footer">
          <button type="button" className="btn" onClick={() => onStepChange(2)}>
            ← Back
          </button>
          <button type="button" className="btn primary" onClick={() => handleSaveCrossovers(isFullRange20)}>
            {isFullRange20 ? "Continue to Measure & PEQ →" : "Save Crossovers & Continue →"}
          </button>
        </div>
      </StepShell>
    );
  }

  if (step === 5) {
    return (
      <StepShell
        step={5}
        title="EQ Only · Step 5: Export EQ & DSP Presets"
        subtitle="Export your solved EQ Only tune cleanly to PC Equalizer software (Equalizer APO, Peace, Fletcher EQ) or hardware DSPs (Helix, MiniDSP, Goldhorn, Generic REW/CSV)."
        stepTitle="Export"
        tags={[
          {
            label: `EQ Only · ${submodeLabel}`,
            tone: "info",
            tooltip: "Export solved PEQ filters with ISP headroom & total channel output gains.",
          },
        ]}
        guideContent={
          <p style={{ margin: 0, fontSize: "0.84rem" }}>
            Choose your PC Equalizer software or hardware DSP below, preview the generated config or biquads, copy to
            clipboard or download the ready-to-import file, and check the headroom / channel gain reminder before
            enabling.
          </p>
        }
      >
        <EqOnlyExportPanel session={session} onBackToEq={() => onStepChange(4)} />
        <div className="step-footer" style={{ marginTop: "0.9rem" }}>
          <button type="button" className="btn" onClick={() => onStepChange(4)}>
            ← Back to Step 4 (Measure &amp; PEQ Loop)
          </button>
          <span />
        </div>
      </StepShell>
    );
  }

  return (
    <StepShell
      step={4}
      title="EQ Only · Step 4: Measure & Iterative PEQ Loop"
      subtitle="Measure each channel silently in the background, solve PEQ filters, export Equalizer APO (.txt), and re-measure anytime."
      stepTitle="Measure & PEQ Loop"
      tags={[{ label: `EQ Only · ${submodeLabel}`, tone: "info", tooltip: "Measure, solve PEQ, export Equalizer APO, and re-measure iteratively." }]}
      guideContent={
        <p style={{ margin: 0, fontSize: "0.84rem" }}>
          Measure each channel silently in the background, solve PEQ against your target curve, download the combined
          Equalizer APO (.txt) file, apply it, and click Re-measure &amp; Refine EQ to verify.
        </p>
      }
    >
      {bannerOffline}
      {err && <div className="banner danger">{err}</div>}
      {cutOnlyNotice && <div className="banner info">{cutOnlyNotice}</div>}
      {statusMsg && <div className="banner info">{statusMsg}</div>}
      <SweepLevelBanner warning={sweepAlert?.warning} action={sweepAlert?.action} busy={measuringId !== null} />

      <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem" }}>
        {session.channels.map((ch) => {
          const count = mmmTraces.filter((t) => t.channel_id === ch.id).length;
          const bands = session.peq_bands_by_channel?.[ch.id] || [];
          const resCh = resultsByCh[ch.id];
          const isPass2Ch = Boolean(
            resCh?.is_pass2_refinement ||
              resCh?.refined_in_place ||
              (session.peq_applied_during_trace_by_channel?.[ch.id]?.length ?? 0) > 0 ||
              session.protective_hpf_applied_during_trace_by_channel?.[ch.id]
          );
          const solveLabel =
            solvingId === ch.id
              ? "Solving..."
              : bands.length === 0
              ? "Solve EQ"
              : isPass2Ch
              ? "Re-solve Pass 2 (Refine)"
              : "Re-solve EQ";
          return (
            <div key={ch.id} className="ch-row">
              <div className="row" style={{ gap: "0.45rem", flexWrap: "wrap" }}>
                <strong>{ch.label}</strong>
                {count > 0 && <span className="badge ok">{count} measured</span>}
                {bands.length > 0 && <span className="badge info">{bands.length} PEQ bands</span>}
                {isPass2Ch && <span className="badge warn">Pass 2 — Refinement</span>}
              </div>
              <div className="row" style={{ gap: "0.45rem" }}>
                <button
                  type="button"
                  className={`btn ${count > 0 ? "" : "primary"}`}
                  disabled={measuringId !== null || removingId !== null || removingAll}
                  onClick={() => handleMeasureChannel(ch.id)}
                >
                  {measuringId === ch.id ? "Measuring..." : count > 0 ? "Measure Again" : "Measure"}
                </button>
                <button
                  type="button"
                  className="btn primary"
                  disabled={count === 0 || solvingId !== null || removingId !== null || removingAll}
                  onClick={() => handleSolveChannel(ch.id)}
                >
                  {solveLabel}
                </button>
                {(count > 0 || bands.length > 0) && (
                  <button
                    type="button"
                    className="btn sm"
                    disabled={measuringId !== null || solvingId !== null || removingId !== null || removingAll}
                    title="Remove saved measurements and PEQ for this speaker to start fresh"
                    onClick={() => handleRemoveChannelMeasurements(ch.id)}
                  >
                    {removingId === ch.id ? "Removing..." : "Remove"}
                  </button>
                )}
              </div>
            </div>
          );
        })}
      </div>

      {(() => {
        const focusedEq = (focusedChartCh && resultsByCh[focusedChartCh]) || activeEq;
        const detLf =
          focusedEq?.detected_lf_rolloff_hz ??
          (focusedChartCh ? session.detected_lf_rolloff_by_channel?.[focusedChartCh] : undefined) ??
          null;
        const detHf =
          focusedEq?.detected_hf_rolloff_hz ??
          (focusedChartCh ? session.detected_hf_rolloff_by_channel?.[focusedChartCh] : undefined) ??
          null;
        return (
          <MaxBandsControl
            budget={maxBands}
            usedBands={
              focusedEq ? focusedEq.bands.filter((b) => b.change_status !== "removed").length : null
            }
            rmsBeforeDb={focusedEq?.rms_before_db ?? null}
            rmsAfterDb={focusedEq?.rms_after_db ?? null}
            canSimplify={mmmTraces.length > 0 || Object.keys(resultsByCh).length > 0}
            busy={solvingId !== null}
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
                  <span>Max Boost Ceiling (+{maxBoostDb.toFixed(1)} dB)</span>
                  <input
                    type="range"
                    min="0"
                    max="6"
                    step="0.5"
                    value={maxBoostDb}
                    disabled={cutOnly}
                    onChange={(e) => setMaxBoostDb(Number(e.target.value))}
                  />
                </label>
                <label
                  className="row"
                  style={{ gap: "0.35rem", fontSize: "0.78rem", color: "var(--text-muted)", cursor: "pointer" }}
                  title="By default, Re-measure & Refine updates your existing PEQ slots in place. Check this to stack a separate additive pass block for Equalizer APO instead."
                >
                  <input
                    type="checkbox"
                    checked={appendRefinement}
                    onChange={(e) => setAppendRefinement(e.target.checked)}
                  />
                  <span>Append Additive Pass</span>
                </label>
              </>
            }
          />
        );
      })()}

      {(() => {
        const maxPeqPeak = headroom?.channels.reduce((mx, c) => Math.max(mx, c.peq_peak_db), 0) ?? 0;
        const minChannelGain = headroom?.channels.reduce((mn, c) => Math.min(mn, c.channel_gain_db), 0) ?? 0;
        const eqApoPreampTrim =
          headroom && !headroom.safe && headroom.recommended_uniform_trim_db < -0.1
            ? headroom.recommended_uniform_trim_db
            : minChannelGain < -0.05 && maxPeqPeak > 0.1
            ? minChannelGain
            : null;
        const hasSolved = Object.keys(resultsByCh).length > 0 || activeEq !== null;
        const anyPass2 = Object.values(resultsByCh).some((r) => r.is_pass2_refinement || r.refined_in_place);
        return (
          <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem" }}>
            <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: "0.5rem" }}>
              <div className="row" style={{ gap: "0.45rem", flexWrap: "wrap", alignItems: "center" }}>
                {hasSolved && eqApoPreampTrim !== null && (
                  <PreampTrimBadge
                    preampDb={eqApoPreampTrim}
                    peqPeakDb={maxPeqPeak}
                    onSwitchToCutOnly={() => {
                      setCutOnlyNotice(
                        "Switched to Cut-Only Mode (<= 0 dB) and re-solved all speakers so no Preamp / Level Trim is required."
                      );
                      void requestEqSolve({ cutOnly: true });
                    }}
                  />
                )}
                {hasSolved && eqApoPreampTrim === null && cutOnly && (
                  <span className="badge ok">Preamp: 0.0 dB (Cut-Only)</span>
                )}
                {(() => {
                  const protEntries = Object.values(session.protective_hpf_by_channel || {}).filter(
                    (p) => p && p.enabled !== false && p.freq_hz > 0
                  );
                  if (protEntries.length === 0) return null;
                  const first = protEntries[0];
                  return (
                    <span
                      className="badge info"
                      title="Subsonic Protective HPF applied to chart, headroom check, and all exports"
                    >
                      Protective HPF: {Math.round(first.freq_hz)} Hz @ {first.slope_db || 12} dB/oct
                    </span>
                  );
                })()}
                {(anyPass2 || activeEq?.is_pass2_refinement || activeEq?.refined_in_place) && (
                  <span className="badge warn">Pass 2 — Refinement</span>
                )}
                {(() => {
                  const maxPass = Object.values(session.peq_bands_by_channel || {}).reduce((mx, bs) => {
                    for (const b of bs || []) {
                      mx = Math.max(mx, b.pass_number || 1);
                    }
                    return mx;
                  }, 0);
                  return maxPass > 1 ? <span className="badge ok">{maxPass} Passes Stacked</span> : null;
                })()}
              </div>
              <div className="row" style={{ gap: "0.5rem", flexWrap: "wrap" }}>
                {(mmmTraces.length > 0 || hasSolved) && (
                  <button
                    type="button"
                    className="btn"
                    disabled={measuringId !== null || solvingId !== null || removingId !== null || removingAll}
                    title="Clear all saved speaker measurements and PEQ bands to start fresh"
                    onClick={handleRemoveAllMeasurements}
                  >
                    {removingAll ? "Removing..." : "Remove All Measurements"}
                  </button>
                )}
                <button
                  type="button"
                  className="btn primary"
                  disabled={measuringId !== null || solvingId !== null || removingId !== null || removingAll}
                  onClick={handleRemeasureAndRefine}
                >
                  Re-measure &amp; Refine EQ
                </button>
              </div>
            </div>
          </div>
        );
      })()}

      {session.eq_only_submode === "iterate" && (
        <DetailFlap summary="Optional: Import Existing PEQ (.txt) Before Refining" defaultOpen={false}>
          <div className="row" style={{ gap: "0.45rem", flexWrap: "wrap" }}>
            <select value={peqUploadChId} onChange={(e) => setPeqUploadChId(e.target.value)}>
              {session.channels.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.label}
                </option>
              ))}
            </select>
            <input
              ref={peqUploadRef}
              type="file"
              accept=".txt"
              style={{ display: "none" }}
              onChange={handleImportExistingPeq}
            />
            <button type="button" className="btn sm" onClick={() => peqUploadRef.current?.click()}>
              Upload REW / Equalizer APO (.txt)
            </button>
          </div>
        </DetailFlap>
      )}

      {(() => {
        const familyById: Record<string, SpeakerColorFamily> = Object.fromEntries(
          session.channels.map((c, idx) => [c.id, getSpeakerColorFamily(idx)])
        );
        const chWithData = session.channels.filter((c) => Boolean(resultsByCh[c.id] || plotsByCh[c.id]?.fr));
        if (chWithData.length === 0 && !activeEq) {
          return (
            <HeadroomBar
              sessionId={session.session_id}
              headroom={headroom}
              onHeadroomUpdate={setHeadroom}
              onSessionUpdate={onSessionUpdate}
            />
          );
        }
        const chWithDataIds = chWithData.map((c) => c.id);
        const legendItems = chWithData.map((c) => ({
          id: c.id,
          label: c.label,
          color: familyById[c.id]?.raw || COMPARE_COLORS[0],
        }));
        const visibleChs = chWithData.filter((c) => !hiddenChartChannels.has(c.id));
        const toggleChartChannel = (cid: string) => {
          setHiddenChartChannels((prev) => {
            const next = toggleChannelInHiddenSet(prev, cid, chWithDataIds);
            if (!next.has(cid)) setFocusedChartCh(cid);
            return next;
          });
        };
        const soloChartChannel = (cid: string) => {
          setFocusedChartCh(cid);
          setHiddenChartChannels(soloChannelInHiddenSet(cid, chWithDataIds));
        };

        const isMultiCompare = visibleChs.length >= 2;
        const selChannel =
          visibleChs.length === 1
            ? visibleChs[0]
            : session.channels.find((c) => c.id === focusedChartCh) || chWithData[0] || null;
        const selEq =
          (selChannel && resultsByCh[selChannel.id]) ||
          visibleChs.map((c) => resultsByCh[c.id]).find(Boolean) ||
          activeEq;
        const selPlot = selChannel ? plotsByCh[selChannel.id] : null;
        const compareSeries: AcousticChartSeries[] = isMultiCompare
          ? visibleChs.flatMap((c): AcousticChartSeries[] => {
              const fam = familyById[c.id] || getSpeakerColorFamily(0);
              const r = resultsByCh[c.id];
              const p = plotsByCh[c.id]?.fr;
              const out: AcousticChartSeries[] = [];
              if (r) {
                if (showRaw || !showPredicted) {
                  out.push({
                    id: `${c.id}_raw`,
                    label: `${c.label} (Raw)`,
                    color: fam.raw,
                    strokeWidth: 2.0,
                    opacity: showPredicted && r.predicted_db.length > 0 ? 0.68 : 1,
                    frequencies_hz: r.frequencies_hz,
                    magnitude_db: r.raw_db,
                  });
                }
                if (showPredicted && r.predicted_db.length > 0) {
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
              } else if (p && showRaw) {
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
        const hpfVals = visibleChs
          .map((c) => c.dsp_state.hpf_hz ?? c.min_safe_hz)
          .filter((v): v is number => v != null && v > 0);
        const lpfVals = visibleChs
          .map((c) => c.dsp_state.lpf_hz)
          .filter((v): v is number => v != null && v > 0);
        const multiPassbandHz: [number | null, number | null] = [
          hpfVals.length > 0 ? Math.min(...hpfVals) : null,
          lpfVals.length > 0 && lpfVals.length === visibleChs.length ? Math.max(...lpfVals) : null,
        ];
        const refEq = (selChannel && resultsByCh[selChannel.id]) || chWithData.map((c) => resultsByCh[c.id]).find(Boolean) || activeEq;
        const peqOverlays: AcousticChartPeqOverlay[] = showPeqFilters
          ? visibleChs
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
        const selFam = (selChannel && familyById[selChannel.id]) || getSpeakerColorFamily(0);
        const cardEq = (focusedChartCh && resultsByCh[focusedChartCh]) || selEq;
        const solvedDspTabs: ManualDspChannelTab[] = session.channels
          .filter((c) => Boolean(resultsByCh[c.id]))
          .map((c) => ({
            id: c.id,
            label: c.label,
            color: familyById[c.id]?.raw || COMPARE_COLORS[0],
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
            <div className="row" style={{ gap: "0.6rem", fontSize: "0.78rem", flexWrap: "wrap" }}>
              <label className="row" style={{ gap: "0.25rem", cursor: "pointer" }}>
                <input type="checkbox" checked={showRaw} onChange={(e) => setShowRaw(e.target.checked)} />
                <span>Raw</span>
              </label>
              <label className="row" style={{ gap: "0.25rem", cursor: "pointer" }}>
                <input type="checkbox" checked={showPredicted} onChange={(e) => setShowPredicted(e.target.checked)} />
                <span>Estimated After-EQ</span>
              </label>
              <label className="row" style={{ gap: "0.25rem", cursor: "pointer" }}>
                <input type="checkbox" checked={showTarget} onChange={(e) => setShowTarget(e.target.checked)} />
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
                style={{
                  gap: "0.25rem",
                  cursor: ambientPlot?.fr ? "pointer" : "not-allowed",
                  opacity: ambientPlot?.fr ? 1 : 0.55,
                }}
                title={
                  ambientPlot?.fr
                    ? "Overlay the saved room noise floor to inspect SNR margin"
                    : "Capture Room Noise Floor in Step 1 to enable"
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
            </div>
          </div>
        );

        const selProt = selChannel ? session.protective_hpf_by_channel?.[selChannel.id] : undefined;
        const selRollHz =
          (selProt?.enabled !== false ? selProt?.freq_hz : null) ??
          selEq?.detected_lf_rolloff_hz ??
          (selChannel ? session.detected_lf_rolloff_by_channel?.[selChannel.id] : undefined) ??
          null;
        const selRollLabel =
          selProt?.enabled !== false && selProt?.freq_hz
            ? `HPF ${Math.round(selProt.freq_hz)} Hz`
            : selRollHz
            ? `LF ${Math.round(selRollHz)} Hz`
            : undefined;
        const multiProtVals = visibleChs
          .map((c) => {
            const p = session.protective_hpf_by_channel?.[c.id];
            return p?.enabled !== false ? p?.freq_hz ?? null : null;
          })
          .filter((v): v is number => v != null);
        const sharedMultiRollHz =
          multiProtVals.length > 0 && new Set(multiProtVals.map((v) => Math.round(v))).size === 1
            ? multiProtVals[0]
            : null;

        return (
          <div style={{ display: "flex", flexDirection: "column", gap: "0.65rem" }}>
            {chartControls}

            {chWithData.length > 0 && visibleChs.length === 0 ? (
              <AllHiddenChartPlaceholder
                count={chWithData.length}
                onShowAll={() => setHiddenChartChannels(new Set())}
              />
            ) : isMultiCompare && compareSeries.length > 0 ? (
              <AcousticChart
                plot={null}
                mode="fr"
                series={compareSeries}
                freqsOverrideHz={refEq?.frequencies_hz}
                targetDb={refEq?.target_db}
                ambientPlot={ambientPlot}
                passbandHz={multiPassbandHz}
                showRaw={showRaw}
                showPredicted={showPredicted}
                showTarget={showTarget}
                showPeqFilters={showPeqFilters}
                showAnnotations={showAnnotations}
                showAmbient={showAmbientFloor}
                rolloffMarkerHz={sharedMultiRollHz}
                rolloffMarkerLabel={sharedMultiRollHz ? `HPF ${Math.round(sharedMultiRollHz)} Hz` : undefined}
                peqOverlays={peqOverlays}
                enableInspector
                inspectorControls={chartControls}
              />
            ) : selEq ? (
              <AcousticChart
                plot={null}
                mode="fr"
                freqsOverrideHz={selEq.frequencies_hz}
                rawOverrideDb={selEq.raw_db}
                targetDb={selEq.target_db}
                predictedDb={selEq.predicted_db}
                nullMasks={selEq.null_masks}
                reflectionSpikes={selEq.reflection_spikes}
                ambientPlot={ambientPlot}
                passbandHz={[selChannel?.dsp_state.hpf_hz ?? null, selChannel?.dsp_state.lpf_hz ?? null]}
                rawColor={selFam.raw}
                predictedColor={selFam.afterEq}
                showRaw={showRaw}
                showPredicted={showPredicted}
                showTarget={showTarget}
                showPeqFilters={showPeqFilters}
                showAnnotations={showAnnotations}
                showAmbient={showAmbientFloor}
                rolloffMarkerHz={selRollHz}
                rolloffMarkerLabel={selRollLabel}
                peqOverlays={peqOverlays}
                titleOverride={`${selChannel?.label || selEq.channel_id} — Solve EQ`}
                enableInspector
                inspectorControls={chartControls}
              />
            ) : selPlot?.fr ? (
              <AcousticChart
                plot={selPlot}
                mode="fr"
                ambientPlot={ambientPlot}
                passbandHz={[selChannel?.dsp_state.hpf_hz ?? null, selChannel?.dsp_state.lpf_hz ?? null]}
                rawColor={selFam.raw}
                showRaw={showRaw}
                showPredicted={false}
                showTarget={false}
                showAmbient={showAmbientFloor}
                rolloffMarkerHz={selRollHz}
                rolloffMarkerLabel={selRollLabel}
                titleOverride={`${selChannel?.label || ""} — Measured FR`}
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
                  "Switched to Cut-Only Mode (<= 0 dB) and re-solved all speakers so no Preamp / Level Trim is required."
                );
                void requestEqSolve({ cutOnly: true });
              }}
            />

            {cardEq && (() => {
              const activeBandCount = cardEq.bands.filter((b) => b.change_status !== "removed").length;
              return (
                <ManualDspCard
                  card={cardEq.dsp_card}
                  channelTabs={solvedDspTabs}
                  activeChannelId={cardEq.channel_id}
                  onSelectChannel={(cid) => setFocusedChartCh(cid)}
                  cutOnly={cutOnly}
                  onSwitchToCutOnly={() => {
                    setCutOnlyNotice(
                      "Switched to Cut-Only Mode (<= 0 dB) and re-solved all speakers so no Preamp / Level Trim is required."
                    );
                    void requestEqSolve({ cutOnly: true });
                  }}
                  collapsible
                  defaultOpen={false}
                  collapsedSummary={`Manual DSP: PEQ Filters (${activeBandCount} bands)`}
                />
              );
            })()}
          </div>
        );
      })()}

      <div className="step-footer">
        <button type="button" className="btn" onClick={() => onStepChange(3)}>
          ← Back to Step 3
        </button>
        <button
          type="button"
          className="btn primary"
          disabled={
            !Object.values(session.peq_bands_by_channel || {}).some((b) =>
              Array.isArray(b) ? b.some((band) => band.change_status !== "removed") : false
            )
          }
          onClick={() => onStepChange(5)}
        >
          Go to Export →
        </button>
      </div>
    </StepShell>
  );
}
