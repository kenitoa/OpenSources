import { privateBinding } from "./inventory";

type EnginePublication = { connected: boolean; publishIp?: string };

export type Template = {
  name: string;
  icon: "server" | "layers" | "activity";
  description: string;
  storage: string;
  endpoint: string;
  allowPrivateIP?: boolean;
  upstream: string;
  authors: string;
  license: string;
  licenseURL: string;
  buildURL: string;
  version: string;
  amd64Digest: string;
  compressedBytes: number;
  user: string;
  network: string;
  capacity: string;
  backup: string;
  upgrade: string;
  reviewedAt: string;
  definition: ReturnType<typeof application>;
};

function application(
  image: string,
  memory: number,
  cpus: number,
  options: {
    command?: string[];
    ports?: { target: number; published: number; protocol: "tcp" }[];
  } = {},
  volume?: { name: string; target: string },
) {
  return {
    services: {
      app: {
        image,
        "x-dotger-memory-mib": memory,
        cpus,
        read_only: true,
        ...options,
        ...(volume
          ? { volumes: [{ source: volume.name, target: volume.target }] }
          : {}),
      },
    },
    ...(volume ? { volumes: { [volume.name]: {} } } : {}),
  };
}

export const templates: Template[] = [
  {
    name: "정적 웹 서버",
    icon: "server",
    description:
      "BusyBox HTTP로 파일을 제공합니다. 처음 시작할 때 웹 루트에 index.html이 없으면 시작 페이지를 만듭니다.",
    storage: "www · /srv/www",
    endpoint: "127.0.0.1:8080",
    allowPrivateIP: true,
    upstream: "https://github.com/vda-linux/busybox_mirror/tree/1_37_0",
    authors: "Bruce Perens와 BusyBox 기여자",
    license: "GPL-2.0",
    licenseURL: "https://busybox.net/license.html",
    buildURL:
      "https://github.com/docker-library/busybox/tree/8767d2837db77ae4e6a3444c3e4bf5c7f240b753",
    version: "BusyBox 1.37.0-glibc",
    amd64Digest:
      "sha256:aa0fa572d0630601cc88d8f42cd617c4703cef2448bef4a1dbfdcd7c64c39e8a",
    compressedBytes: 2210832,
    user: "root (이미지 USER 미지정)",
    network: "HTTP · TCP 8080. 인증과 TLS가 없어 공개 가능한 파일만 두세요.",
    capacity: "웹 파일 용량과 동시 접속 수에 따라 달라집니다.",
    backup:
      "파일 변경을 멈추고 www 볼륨 전체를 백업하세요. 복구 후 index.html과 파일 권한을 확인하세요.",
    upgrade:
      "별도 DB가 없습니다. 새 이미지의 httpd 동작과 웹 루트 쓰기 권한을 확인하세요. index.html이 없으면 다시 생성됩니다.",
    reviewedAt: "2026-12-29",
    definition: application(
      "busybox:1.37.0@sha256:5b0da975d434fb4475a57a353c505122dffbe8b066b7414a3a4391e20bc41028",
      64,
      0.25,
      {
        command: [
          "sh",
          "-c",
          "if [ ! -e /srv/www/index.html ]; then printf '%s' '<!doctype html><title>Dotger</title><h1>Dotger HTTP</h1>' > /srv/www/index.html || exit 1; fi; exec httpd -f -p 8080 -h /srv/www",
        ],
        ports: [{ target: 8080, published: 8080, protocol: "tcp" }],
      },
      { name: "www", target: "/srv/www" },
    ),
  },
  {
    name: "이미지 레지스트리",
    icon: "layers",
    description:
      "로컬에서 빌드한 이미지를 보관합니다. 인증과 TLS가 포함되지 않아 호스트 내부에서만 사용하세요.",
    storage: "images · /var/lib/registry",
    endpoint: "127.0.0.1:5000",
    upstream: "https://github.com/distribution/distribution/tree/v2.8.3",
    authors: "Docker와 Distribution 프로젝트 기여자",
    license: "Apache-2.0",
    licenseURL:
      "https://github.com/distribution/distribution/blob/v2.8.3/LICENSE",
    buildURL:
      "https://github.com/distribution/distribution-library-image/tree/39dd72feaab7066334829d6945c54bc51a0aee98",
    version: "Distribution Registry 2.8.3",
    amd64Digest:
      "sha256:46faa9a1ae6813194b53921a370f2f4f8c5e1aae228a89bceafef5847a6a3278",
    compressedBytes: 10118460,
    user: "root (이미지 USER 미지정)",
    network:
      "Registry HTTP API · TCP 5000. 인증과 TLS가 없어 호스트 게시 주소는 루프백으로 제한합니다. 프로젝트 네트워크의 다른 서비스도 접근할 수 있습니다.",
    capacity:
      "저장하는 이미지 레이어와 업로드 임시 공간이 필요합니다. 데이터 볼륨의 남은 공간을 점검하세요.",
    backup:
      "이미지 업로드를 중단하고 서비스를 멈춘 후 images 볼륨 전체를 백업하세요. 복원한 사본에서 이미지 내려받기를 확인하세요.",
    upgrade:
      "기본 파일 저장소를 사용합니다. 주 버전 변경 전 구성·저장 형식의 이전 절차와 클라이언트 호환성을 확인하세요. 자동 데이터 이전은 제공하지 않습니다.",
    reviewedAt: "2026-12-29",
    definition: application(
      "registry:2.8.3@sha256:a3d8aaa63ed8681a604f1dea0aa03f100d5895b6a58ace528858a7b332415373",
      256,
      0.5,
      { ports: [{ target: 5000, published: 5000, protocol: "tcp" }] },
      { name: "images", target: "/var/lib/registry" },
    ),
  },
  {
    name: "메모리 캐시",
    icon: "activity",
    description:
      "같은 프로젝트의 앱이 app:11211로 사용할 수 있는 Memcached입니다. 캐시 한도는 64 MiB이며 재시작하면 비워집니다.",
    storage: "영구 저장 없음",
    endpoint: "프로젝트 내부",
    upstream: "https://github.com/memcached/memcached/tree/1.6.47",
    authors:
      "Danga Interactive · Anatoly Vorobey, Brad Fitzpatrick, Alan Kasindorf와 Memcached 기여자",
    license: "BSD-3-Clause",
    licenseURL: "https://github.com/memcached/memcached/blob/1.6.47/LICENSE",
    buildURL:
      "https://github.com/docker-library/memcached/tree/f9769c6cc111e289fc5d504c308749a883f58866",
    version: "Memcached 1.6.47-alpine",
    amd64Digest:
      "sha256:b1b75797dad91ff5b3b95b65e84886451a3433ddb28897ea7538dcb23d3919d0",
    compressedBytes: 6006928,
    user: "memcache",
    network:
      "프로젝트 내부 app:11211/TCP · UDP 비활성 · 호스트 포트 미게시. 인증이 없으므로 신뢰하는 서비스만 연결하세요.",
    capacity:
      "캐시 데이터 64 MiB, 최대 128개 연결, 작업 스레드 1개입니다. 프로세스와 연결의 메모리는 추가로 사용합니다.",
    backup:
      "캐시는 휘발성입니다. 원본 데이터는 별도로 백업하고 재시작 후 캐시가 비어 있어도 앱이 동작하는지 확인하세요.",
    upgrade:
      "DB 이전은 없습니다. 클라이언트 호환성과 재시작 직후 원본 저장소에 몰릴 부하를 확인하세요.",
    reviewedAt: "2026-12-29",
    definition: application(
      "memcached:1.6-alpine@sha256:6cddaa7796e9322de7ca2778b48ed7878c51b6514acaa68773f3282a75c76f32",
      128,
      0.5,
      { command: ["memcached", "-m", "64", "-c", "128", "-t", "1", "-U", "0"] },
    ),
  },
];

// Accept only canonical RFC 1918 addresses. The control service and hostd also
// require this exact address to be present in both publication policies.
export function templatePublishIP(
  template: Template,
  engine?: EnginePublication,
) {
  if (
    !template.allowPrivateIP ||
    !template.definition.services.app.ports?.length
  )
    return undefined;
  return privateBinding(engine);
}

export function templateDraft(
  template: Template,
  selected?: string,
  engine?: EnginePublication,
) {
  const { definition } = template;
  if (!selected) return JSON.stringify(definition, null, 2);
  if (templatePublishIP(template, engine) !== selected) return undefined;
  const app = definition.services.app;
  const ports = app.ports?.map((port) => ({ ...port, host_ip: selected }));
  return JSON.stringify(
    { ...definition, services: { app: { ...app, ports } } },
    null,
    2,
  );
}

export function localDraft(image: string) {
  if (
    !/^[a-zA-Z0-9][a-zA-Z0-9._/@:+-]{0,255}$/.test(image) ||
    image.includes("..")
  )
    return undefined;
  return application(image, 128, 0.5);
}
