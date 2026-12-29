import { useState } from "react";
import type { Dashboard } from "./api";
import type { Page } from "./App";
import { Icon } from "./components";
import { inventoryObserved } from "./host-summary";

export function showGuideByDefault(data: Dashboard) {
  if (data.jobs.length || data.counts.projects || data.counts.containers)
    return false;
  return inventoryObserved(data, "containers") || !data.engine.connected;
}

export function composeStatus(data: Dashboard) {
  if (!data.engine.connected) return "Docker 연결 필요";
  if (data.engine.composeEnabled === undefined) return "실행기 확인 필요";
  return data.engine.composeEnabled ? "실행기 활성화" : "실행기 비활성화";
}

export function FirstAppGuide({
  data,
  navigate,
  preference,
  onChange,
}: {
  data: Dashboard;
  navigate: (page: Page) => void;
  preference: boolean | null;
  onChange: (open: boolean) => void;
}) {
  // New observations must not hide the currently focused guide step.
  const [initiallyOpen] = useState(() => showGuideByDefault(data));
  const open = preference ?? initiallyOpen;
  const projects = data.counts.projects;
  return (
    <section className="panel dashboard-guide" aria-label="첫 앱 안내">
      <h2>
        <button
          type="button"
          aria-expanded={open}
          aria-controls="first-app-steps"
          onClick={() => onChange(!open)}
        >
          <Icon name="play" size={16} />첫 앱 시작하기
          <span>{open ? "안내 접기" : "안내 보기"}</span>
          <Icon name="chevron" size={16} />
        </button>
      </h2>
      <div id="first-app-steps" hidden={!open}>
        <p className="guide-prerequisites">
          <strong>{composeStatus(data)}</strong>
          {!data.engine.connected
            ? "Linux 장비의 Docker 연결을 먼저 확인하세요. 연결 전에도 프로젝트를 준비할 수 있습니다."
            : data.engine.composeEnabled
              ? "배포 전 이미지와 포트, 저장할 데이터를 확인하세요."
              : "구성을 미리 검토할 수 있습니다. 실제 배포에는 Linux 호스트의 Compose 실행기가 필요합니다."}
        </p>
        <ol>
          <li>
            <strong>프로젝트 준비</strong>
            <p>
              {projects === undefined
                ? "앱과 배포 이력을 관리할 프로젝트를 선택하세요."
                : projects === 0
                  ? "앱을 관리할 프로젝트를 만드세요."
                  : `조회 가능한 프로젝트 ${projects}개 중 하나를 선택하거나 새로 만드세요.`}
            </p>
            <button
              className="text-button"
              onClick={() => navigate("projects")}
            >
              프로젝트 열기 <Icon name="arrow" size={14} />
            </button>
          </li>
          <li>
            <strong>앱 구성과 배포</strong>
            <p>템플릿으로 시작하거나 Compose YAML 파일을 가져와 검토하세요.</p>
            <button className="text-button" onClick={() => navigate("catalog")}>
              앱 템플릿 <Icon name="arrow" size={14} />
            </button>
            <button className="text-button" onClick={() => navigate("compose")}>
              Compose 열기 <Icon name="arrow" size={14} />
            </button>
          </li>
          <li>
            <strong>접속 확인</strong>
            <p>
              {!data.engine.connected
                ? "Docker 연결 후 실제 게시된 포트와 접속 가능한 주소를 확인하세요."
                : data.engine.publishIp
                  ? `관리망 주소 ${data.engine.publishIp}에 포트를 게시할 수 있습니다. 앱별 접속 주소를 확인하세요.`
                  : "현재 포트는 호스트 내부에만 게시됩니다. 다른 기기에서 접속하려면 관리망 설정을 확인하세요."}
            </p>
            <button className="text-button" onClick={() => navigate("access")}>
              접속 경로 확인 <Icon name="arrow" size={14} />
            </button>
          </li>
          <li>
            <strong>데이터 보호</strong>
            <p>
              {data.configured?.recovery === false
                ? "앱 복구 서비스가 미설정입니다. 앱 데이터 백업을 별도로 준비하세요."
                : "재부팅 후 저장한 데이터를 확인하고 격리된 환경에서 복원을 시험하세요."}
            </p>
            <button
              className="text-button"
              onClick={() => navigate("application-recovery")}
            >
              앱 복원 점검 <Icon name="arrow" size={14} />
            </button>
          </li>
        </ol>
      </div>
    </section>
  );
}
