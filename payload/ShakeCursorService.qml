pragma Singleton

import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Services.Compositor

Singleton {
  id: root

  property bool initialized: false
  property bool shakeActive: false
  property bool transitionRunning: false
  property int currentCursorSize: 24
  property int desiredCursorSize: 24
  property var transitionSteps: []
  property int transitionStepIndex: -1

  readonly property string shellConfigHome: Quickshell.env("XDG_CONFIG_HOME") || (Quickshell.env("HOME") + "/.config")
  readonly property string detectorScript: Qt.resolvedUrl("../../Scripts/python/src/control/shake-cursor-detector.py").toString().replace("file://", "")
  readonly property string cursorOverridePath: shellConfigHome + "/niri/cfg/cursor-locate.kdl"
  readonly property string blankOverrideContent: "// Managed by Noctalia ShakeCursorService.\n"

  property string pendingOverrideContent: blankOverrideContent
  property string appliedOverrideContent: ""
  property string inFlightOverrideContent: ""

  function init() {
    if (initialized) {
      syncRunningState();
      return;
    }

    initialized = true;
    syncRunningState();
  }

  function syncRunningState() {
    if (!initialized) {
      return;
    }

    shakeActive = false;
    transitionRunning = false;
    transitionStepTimer.stop();
    transitionSteps = [];
    transitionStepIndex = -1;
    currentCursorSize = baseCursorSize();
    desiredCursorSize = currentCursorSize;
    pendingOverrideContent = blankOverrideContent;
    startApplyIfNeeded();

    if (CompositorService.isNiri && Settings.data.accessibility.shakeCursorEnabled) {
      startDetector();
    } else {
      stopDetector();
    }
  }

  function startDetector() {
    if (detectorProcess.running) {
      return;
    }

    detectorProcess.command = [
      "python3",
      detectorScript,
      "--window-ms", "550",
      "--min-horizontal-path", "85",
      "--max-net-ratio", "0.60",
      "--max-vertical-ratio", "1.4",
      "--min-direction-changes", "2",
      "--min-horizontal-delta", "1",
      "--keepalive-ms", String(Math.max(60, refreshIntervalMs() * 2)),
      "--idle-ms", String(activityReleaseDelayMs())
    ];
    detectorProcess.running = true;
    Logger.i("ShakeCursorService", "Starting shake detector");
  }

  function stopDetector() {
    detectorRestartTimer.stop();
    if (detectorProcess.running) {
      detectorProcess.running = false;
    }
  }

  function baseCursorSize() {
    const envValue = Number(Quickshell.env("XCURSOR_SIZE"));
    if (Number.isFinite(envValue) && envValue > 0) {
      return Math.round(envValue);
    }

    return 24;
  }

  function magnifiedCursorSize() {
    const magnification = Math.max(1.1, Number(Settings.data.accessibility.shakeCursorMagnification) || 2.5);
    const baseSize = baseCursorSize();
    return Math.max(baseSize + 16, Math.round(baseSize * magnification));
  }

  function activityReleaseDelayMs() {
    const configured = Number(Settings.data.accessibility.shakeCursorDurationMs) || 900;
    return Math.max(110, Math.min(320, Math.round(configured * 0.2)));
  }

  function transitionDurationMs(growing) {
    const configured = Number(Settings.data.accessibility.shakeCursorDurationMs) || 900;
    const ratio = growing ? 0.16 : 0.22;
    return Math.max(90, Math.min(240, Math.round(configured * ratio)));
  }

  function refreshIntervalMs() {
    const displays = CompositorService.displayScales || {};
    const displayNames = Object.keys(displays);

    if (displayNames.length > 0) {
      const refreshMilliHz = Number(displays[displayNames[0]].refresh_rate) || 0;
      if (refreshMilliHz > 0) {
        return Math.max(4, Math.round(1000 / (refreshMilliHz / 1000.0)));
      }
    }

    return 16;
  }

  function buildTransitionSteps(fromSize, toSize) {
    const start = Math.round(fromSize);
    const end = Math.round(toSize);

    if (start === end) {
      return [];
    }

    const growing = end > start;
    const duration = transitionDurationMs(growing);
    const stepCount = Math.max(1, Math.ceil(duration / refreshIntervalMs()));
    const steps = [];

    for (let step = 1; step <= stepCount; step++) {
      const progress = step / stepCount;
      const eased = growing
          ? (1 - Math.pow(1 - progress, 3))
          : (progress * progress * (3 - 2 * progress));
      const nextSize = Math.round(start + ((end - start) * eased));

      if (steps.length === 0 || steps[steps.length - 1] !== nextSize) {
        steps.push(nextSize);
      }
    }

    if (steps.length === 0 || steps[steps.length - 1] !== end) {
      steps.push(end);
    }

    return steps;
  }

  function buildOverrideContent() {
    const baseSize = baseCursorSize();
    const targetSize = Math.max(baseSize, Math.round(currentCursorSize));

    if (targetSize <= baseSize) {
      return blankOverrideContent;
    }

    return "// Managed by Noctalia ShakeCursorService.\n"
        + "cursor {\n"
        + "    xcursor-size " + targetSize + "\n"
        + "}\n";
  }

  function queueOverrideApply() {
    pendingOverrideContent = buildOverrideContent();
    startApplyIfNeeded();
  }

  function clearTransitionState() {
    transitionRunning = false;
    transitionStepTimer.stop();
    transitionSteps = [];
    transitionStepIndex = -1;
  }

  function retargetCursor(targetSize) {
    const baseSize = baseCursorSize();
    desiredCursorSize = Math.max(baseSize, Math.round(targetSize));

    if (currentCursorSize === desiredCursorSize && !transitionRunning) {
      queueOverrideApply();
      return;
    }

    transitionSteps = buildTransitionSteps(currentCursorSize, desiredCursorSize);
    transitionStepIndex = -1;
    transitionRunning = transitionSteps.length > 0;
    transitionStepTimer.stop();

    if (!transitionRunning) {
      currentCursorSize = desiredCursorSize;
      queueOverrideApply();
      return;
    }

    if (!applyOverrideProcess.running) {
      advanceTransitionStep();
    }
  }

  function completeTransitionIfSettled() {
    if (!transitionRunning) {
      return;
    }

    if (transitionStepIndex < transitionSteps.length - 1) {
      return;
    }

    clearTransitionState();

    if (currentCursorSize !== desiredCursorSize) {
      Qt.callLater(function () {
        root.retargetCursor(root.desiredCursorSize);
      });
    }
  }

  function scheduleNextTransitionStep() {
    if (!transitionRunning) {
      return;
    }

    if (transitionStepIndex >= transitionSteps.length - 1) {
      completeTransitionIfSettled();
      return;
    }

    transitionStepTimer.interval = refreshIntervalMs();
    transitionStepTimer.restart();
  }

  function advanceTransitionStep() {
    if (!transitionRunning) {
      return;
    }

    transitionStepIndex += 1;
    if (transitionStepIndex >= transitionSteps.length) {
      completeTransitionIfSettled();
      return;
    }

    currentCursorSize = transitionSteps[transitionStepIndex];
    queueOverrideApply();

    if (!applyOverrideProcess.running && pendingOverrideContent === appliedOverrideContent) {
      scheduleNextTransitionStep();
    }
  }

  function handleShakeActive() {
    const peakSize = magnifiedCursorSize();
    shakeActive = true;

    if (desiredCursorSize === peakSize && (transitionRunning || currentCursorSize === peakSize)) {
      return;
    }

    Logger.i("ShakeCursorService", "Shake active, enlarging cursor");
    retargetCursor(peakSize);
  }

  function handleShakeEnded() {
    const baseSize = baseCursorSize();
    shakeActive = false;

    if (desiredCursorSize === baseSize && (transitionRunning || currentCursorSize === baseSize)) {
      return;
    }

    Logger.i("ShakeCursorService", "Shake ended, restoring cursor");
    retargetCursor(baseSize);
  }

  function startApplyIfNeeded() {
    if (!initialized || !CompositorService.isNiri || applyOverrideProcess.running) {
      return;
    }

    if (pendingOverrideContent === appliedOverrideContent) {
      return;
    }

    inFlightOverrideContent = pendingOverrideContent;
    applyOverrideProcess.command = [
      "sh",
      "-lc",
      "printf '%s' \"$2\" > \"$1\" && niri msg action load-config-file",
      "shake-cursor-apply",
      cursorOverridePath,
      inFlightOverrideContent
    ];
    applyOverrideProcess.running = true;
  }

  Timer {
    id: transitionStepTimer
    interval: 16
    repeat: false
    running: false
    onTriggered: root.advanceTransitionStep()
  }

  Timer {
    id: detectorRestartTimer
    interval: 2000
    repeat: false
    onTriggered: {
      if (root.initialized && CompositorService.isNiri && Settings.data.accessibility.shakeCursorEnabled) {
        root.startDetector();
      }
    }
  }

  Connections {
    target: Settings.data.accessibility
    function onShakeCursorEnabledChanged() {
      root.syncRunningState();
    }
    function onShakeCursorMagnificationChanged() {
      if (root.shakeActive) {
        root.retargetCursor(root.magnifiedCursorSize());
      }
    }
    function onShakeCursorDurationMsChanged() {
      if (root.shakeActive) {
        root.retargetCursor(root.magnifiedCursorSize());
      } else {
        root.retargetCursor(root.baseCursorSize());
      }

      if (CompositorService.isNiri && Settings.data.accessibility.shakeCursorEnabled) {
        root.stopDetector();
        root.startDetector();
      }
    }
  }

  Connections {
    target: CompositorService
    function onIsNiriChanged() {
      root.syncRunningState();
    }
    function onDisplayScalesChanged() {
      if (root.transitionRunning) {
        transitionStepTimer.interval = root.refreshIntervalMs();
      }
    }
  }

  Process {
    id: detectorProcess
    running: false

    stdout: SplitParser {
      onRead: function (line) {
        try {
          const payload = JSON.parse(line);
          if (payload.type === "shake-start" || payload.type === "shake-continue") {
            root.handleShakeActive();
          } else if (payload.type === "shake-end") {
            root.handleShakeEnded();
          }
        } catch (error) {
          Logger.w("ShakeCursorService", "Invalid detector payload:", line, error);
        }
      }
    }

    stderr: SplitParser {
      onRead: function (line) {
        Logger.w("ShakeCursorService", "Detector stderr:", line);
      }
    }

    onExited: function (exitCode, exitStatus) {
      if (!root.initialized) {
        return;
      }

      if (exitCode !== 0 && CompositorService.isNiri && Settings.data.accessibility.shakeCursorEnabled) {
        Logger.w("ShakeCursorService", "Detector exited with code:", exitCode, "status:", exitStatus);
      }

      if (CompositorService.isNiri && Settings.data.accessibility.shakeCursorEnabled) {
        detectorRestartTimer.restart();
      }
    }
  }

  Process {
    id: applyOverrideProcess
    running: false

    stdout: StdioCollector {}
    stderr: StdioCollector {}

    onExited: function (exitCode, exitStatus) {
      if (exitCode === 0) {
        appliedOverrideContent = inFlightOverrideContent;
        Logger.d("ShakeCursorService", "Applied cursor override");
      } else {
        root.clearTransitionState();
        Logger.e(
          "ShakeCursorService",
          "Failed to apply cursor override:",
          exitCode,
          exitStatus,
          String(stderr.text || "").trim()
        );
      }

      inFlightOverrideContent = "";

      if (exitCode === 0 && pendingOverrideContent !== appliedOverrideContent) {
        Qt.callLater(root.startApplyIfNeeded);
        return;
      }

      if (exitCode === 0 && root.transitionRunning) {
        root.scheduleNextTransitionStep();
      }
    }
  }
}
