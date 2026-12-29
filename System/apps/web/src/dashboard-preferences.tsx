import { useState } from "react";
import { Icon, Modal } from "./components";

const widgets = {
  readings: "호스트 자원",
  inventory: "Docker 리소스",
  host: "호스트 상태",
  shortcuts: "빠른 작업",
  jobs: "최근 작업",
};
type Widget = keyof typeof widgets;
const widgetKeys = Object.keys(widgets) as Widget[];
const intervals = [15, 30, 60, 0] as const;
type Interval = (typeof intervals)[number];
type Preferences = {
  visible: Record<Widget, boolean>;
  guide: boolean | null;
  interval: Interval;
};
const defaults: Preferences = {
  visible: {
    readings: true,
    inventory: true,
    host: true,
    shortcuts: true,
    jobs: true,
  },
  guide: null,
  interval: 15,
};

export function parsePreferences(raw: string | null): Preferences {
  if (!raw || raw.length > 512) return defaults;
  try {
    const saved = JSON.parse(raw);
    const visible = { ...defaults.visible };
    for (const key of widgetKeys) {
      if (typeof saved?.visible?.[key] === "boolean")
        visible[key] = saved.visible[key];
    }
    return {
      visible,
      guide: typeof saved?.guide === "boolean" ? saved.guide : null,
      interval:
        intervals.find((seconds) => seconds === saved?.interval) ??
        defaults.interval,
    };
  } catch {
    return defaults;
  }
}

export function useDashboardPreferences(userId: string) {
  const key = "dotger.dashboard.v1." + userId;
  const [settings, setSettings] = useState(() => {
    try {
      return parsePreferences(window.localStorage.getItem(key));
    } catch {
      return defaults;
    }
  });
  const [temporary, setTemporary] = useState(false);
  function save(next: Preferences) {
    setSettings(next);
    // Never persist host readings, session credentials or job history.
    try {
      window.localStorage.setItem(key, JSON.stringify(next));
      setTemporary(false);
    } catch {
      setTemporary(true);
    }
  }
  return { settings, save, temporary };
}

export function DashboardSettings({
  settings,
  save,
}: {
  settings: Preferences;
  save: (next: Preferences) => void;
}) {
  const [draft, setDraft] = useState<Preferences>();
  return (
    <>
      <button
        type="button"
        className="button button-ghost dashboard-edit"
        aria-label="화면 구성"
        aria-haspopup="dialog"
        onClick={() => setDraft(settings)}
      >
        <Icon name="settings" />
        화면 구성
      </button>
      {draft && (
        <Modal
          title="화면 구성"
          description="선택한 설정은 이 브라우저에서 현재 계정에만 적용됩니다."
          onClose={() => setDraft(undefined)}
        >
          <div className="modal-body dashboard-options">
            <fieldset>
              <legend>표시할 위젯</legend>
              {widgetKeys.map((key) => (
                <label key={key}>
                  <input
                    type="checkbox"
                    checked={draft.visible[key]}
                    onChange={(event) =>
                      setDraft({
                        ...draft,
                        visible: {
                          ...draft.visible,
                          [key]: event.target.checked,
                        },
                      })
                    }
                  />
                  {widgets[key]}
                </label>
              ))}
            </fieldset>
            <p>연결 상태와 주의가 필요한 항목은 항상 표시합니다.</p>
            <label>
              자동 갱신
              <select
                value={draft.interval}
                onChange={(event) => {
                  const interval = intervals.find(
                    (v) => String(v) === event.target.value,
                  );
                  if (interval !== undefined) setDraft({ ...draft, interval });
                }}
              >
                {intervals.map((seconds) => (
                  <option key={seconds} value={seconds}>
                    {seconds ? `${seconds}초마다` : "수동으로만 갱신"}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <div className="modal-footer dashboard-options-footer">
            <button
              className="text-button"
              type="button"
              onClick={() => setDraft(defaults)}
            >
              기본값으로
            </button>
            <button
              className="button button-ghost"
              type="button"
              onClick={() => setDraft(undefined)}
            >
              취소
            </button>
            <button
              className="button button-primary"
              type="button"
              onClick={() => {
                save(draft);
                setDraft(undefined);
              }}
            >
              적용
            </button>
          </div>
        </Modal>
      )}
    </>
  );
}
