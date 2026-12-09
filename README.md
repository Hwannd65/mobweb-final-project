# 스터디룸 관리

카메라로 재실과 가방을 감지하는 스터디룸 관리 프로젝트다. 공통평가 02의 실행 소스를 기말 폴더에서 재사용한다. Edge는 사람·가방 감지 표본을 Django에 전송하며, 판정에 따라 저장한 사진은 Django 웹과 관리자 Android 앱에서 같은 게시물 ID로 조회한다.

## 1. Django

기말 폴더에서 터미널을 열고 실행한다. 예시는 Python 3.13 기준이다.

```sh
cd Service_System
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
export DJANGO_SECRET_KEY="$(openssl rand -hex 48)"
python manage.py migrate
python manage.py createsuperuser
python manage.py shell
```

관리자와 별개로 Edge 전용 계정을 만든다. 아래 코드는 Django 셸에 입력한다.

```python
from getpass import getpass
from django.contrib.auth.models import Group, User

edge = User.objects.create_user("studyroom_edge", password=getpass("Edge password: "))
edge_group, _ = Group.objects.get_or_create(name="edge")
edge.groups.add(edge_group)
exit()
```

```sh
python manage.py runserver 127.0.0.1:8000
```

관리자 웹은 `http://127.0.0.1:8000/`에서 연다. 로그인은 기존 `POST /api-token-auth/`를 사용한다. `GET /api/me/`는 `admin`(Django 스태프), `edge`(`edge` 그룹의 일반 계정), `member` 역할을 반환한다. Edge 토큰은 `POST /api_root/Post/`에 제목·본문·JPEG를 보내 게시물 ID를 받는다. 관리자 토큰과 웹 세션은 `GET /api_root/Post/{id}/image/`에서 보호된 파일을 읽는다.

## 2. Edge

새 터미널의 기말 폴더에서 실행한다. 공통평가 02의 기존 YOLOv5 가상 환경이 있으면 그 환경의 Python으로 실행할 수 있다.

```sh
cd Edge_System
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.lock.txt
export YOLO_USERNAME=studyroom_edge
python detect.py --source data/images/bus.jpg --weights yolov5s.pt --device cpu \
  --classes 0 --nosave --upload --server-url http://127.0.0.1:8000
```

비밀번호는 실행 시 입력한다. 로컬에 `yolov5s.pt`가 없다면 기존 모델 가중치 경로를 `--weights`에 지정한다. 로그의 `id`와 저장 JPEG 경로를 확인한다.

### iPhone 연속성 카메라

공통평가 02와 같은 방식으로 iPhone을 Mac의 연속성 카메라로 연결한다. 이 Mac에서 공통평가 02가 확인한 카메라 번호는 `1`이다. iPhone을 출입구와 가방 위치가 보이도록 고정한 뒤, macOS에서 카메라 사용을 허용한 터미널에서 실행한다.

```sh
python detect.py --source 1 --weights yolov5s.pt --device cpu \
  --classes 0 --conf-thres 0.6 --nosave --upload --server-url http://127.0.0.1:8000
```

이 명령은 사람 등장 프레임을 바로 게시해 공통 연동을 확인한다. 제출용 식별 문자열은 실행 전에 `STUDYROOM_POST_TAG`에 학번 뒤 4자리를 넣는다.

## 3. Android

Android Studio에서 `Client_System` 폴더를 열고 에뮬레이터에 실행한다. Android SDK 37과 JDK 25를 사용한다. 기본 서버는 호스트 Django의 에뮬레이터 주소인 `http://10.0.2.2:8000`이다. 로컬 네트워크 권한이 표시되면 허용한다. 관리자의 **사진** 탭에서 기존 게시물 목록을 볼 수 있다. 목록의 사진을 누르면 게시물 ID와 이미지가 상세에 표시된다.

물리 기기를 USB로 연결한 경우 `adb reverse tcp:8000 tcp:8000`을 실행하고 `./gradlew :app:assembleDebug -PphotoBlogUrl=http://127.0.0.1:8000`으로 빌드한 APK를 사용한다. 기말 Django를 클라우드에 배포한 뒤에는 `-PphotoBlogUrl=https://<기말 서버>`를 빌드에 전달하고 Edge에도 같은 HTTPS 서버를 지정한다. Django의 `private_media/`는 웹 서버의 공개 정적 파일 매핑에서 제외한다.

## 구현 2단계 · Django 예약과 판정

`Service_System`에서 `python manage.py migrate`를 실행한다. 운영 시 외부 예약 서비스나 건물 키오스크에서 예약을 접수한다고 가정한다. 시연에서는 Django 관리자 화면의 **Reservations**에서 예약자와 시작·종료 시각을 등록한다. 강의 시연의 반복 간격은 서버 실행 전에 `STUDYROOM_ALERT_REPEAT_SECONDS=10`으로 지정한다. 기본 간격은 600초다.

- Edge 토큰으로 `POST /api/edge/samples/`에 `sample_id`, `captured_at`, `frame_ok`, `person_detected`, `bag_detected`를 JSON으로 보낸다. ID는 룸의 이전 ID보다 커야 하고 재시도는 원래 ID와 촬영 시각을 사용한다. 촬영 실패에는 검출값과 `captured_at`을 `null`로 보내고 `observed_at`에 실패 확인 시각을 보낸다. 시각에는 시간대 정보를 넣는다. 응답의 `result`는 `processed`, `duplicate`, `ignored` 중 하나다.
- `photo_request`가 있으면 요청의 `sample_id`에 해당하는 JPEG를 `photo_request_id`와 함께 `POST /api_root/Post/`에 multipart로 보낸다. 제목·본문을 생략하면 Django가 요청 사유와 표본 ID를 사용한다. 성공은 201, 저장된 요청의 재시도는 같은 게시물 ID와 200, 미완료 요청이 만료된 경우 410이다. 로컬의 1단계 시연에서는 기존 ID 없는 게시 방식도 사용할 수 있다. 승인된 사진만 받는 경로를 로컬에서 검증하려면 `STUDYROOM_ALLOW_UNREQUESTED_PHOTOS=0`으로 실행한다. 운영 설정에서는 승인 ID가 기본으로 필요하다.
- 관리자는 `GET /api/admin/room/`, `GET /api/admin/bag-records/`, `GET /api/me/alerts/`로 현황·가방 이력·관리자 알림을 조회한다. 사진 상태는 `pending`, `ready`, `unavailable`이며 연결된 게시물은 `post_id`로 찾는다.

`python manage.py test blog.test_studyroom`으로 가입된 이용자의 예약, 감지 표본, 사진 업로드와 조회까지 Django API 흐름을 재현할 수 있다.

## 구현 3단계 · iPhone 실시간 Edge 연동

Django를 실행하는 터미널에서 승인 사진만 받도록 설정한다. 관리 화면에서 현재 시각을 포함하는 테스트 예약을 먼저 등록할 수 있다.

```sh
STUDYROOM_ALLOW_UNREQUESTED_PHOTOS=0 STUDYROOM_ALERT_REPEAT_SECONDS=10 \
  python manage.py runserver 127.0.0.1:8000
```

iPhone을 Mac의 연속성 카메라로 연결하고, YOLOv5 가상 환경을 활성화한 터미널에서 실행한다. 이전 확인에서 이 Mac의 iPhone은 카메라 번호 `1`이었다. 미리보기를 보려면 `--view-img`를 붙인다. 종료는 `Ctrl+C`를 사용한다.

```sh
cd Edge_System
export YOLO_USERNAME=studyroom_edge
python detect.py --study-room --source 1 --weights yolov5s.pt --device cpu \
  --server-url http://127.0.0.1:8000
```

- `Room sample` 로그의 `person`은 사람 검출 여부이며, `bag`은 `backpack`, `handbag`, `suitcase` 중 하나라도 검출됐는지를 뜻한다. 새 프레임을 읽지 못한 주기의 표본은 `frame_ok=False`로 전송한다.
- 최근 10초의 표본 프레임을 메모리에 보관한다. Django가 지정한 프레임만 JPEG로 인코딩해 기존 게시 API로 전송한다. 업로드를 재시도할 때는 요청 ID와 JPEG를 그대로 사용하며, 별도 작업에서 처리해 표본 전송을 계속한다.
- 예약 중 사람이나 가방이 보여도 `photo_request_id=None`이 이어지는지 확인한다. 퇴실 지연이 성립하면 Edge 로그의 `sample_id`, `photo_request_id`, `post_id`를 이어 대조한다. 관리자 로그인 후 `/post/<post_id>/`에서 사진을 확인한다.

## 구현 4단계 · Android 관리자 화면

- 앱은 Django가 관리자 권한을 확인한 계정으로 로그인할 수 있다. 예약·알림·사진 시각은 한국 시간으로 표시한다.
- **사진**은 한국 시간 기준 날짜별로 묶으며 각 카드에도 날짜와 시간을 표시한다. **전체 룸**에서는 카드에 **룸1**을 표시하고, **룸1**을 선택하면 카드에는 날짜와 시간만 표시한다. 앱과 Django 웹은 판정 사진을 촬영일로, 이전 연동 사진을 등록일로 찾는다.
- 상단 **종 아이콘**에서 전체 알림을 최신순으로 본다. 알림은 한국 시간 기준 날짜로 나뉘며 각 줄에 `[룸1]`, 사건 유형, 경과 시간이 표시된다. 알림을 누르면 빨간 읽지 않음 표시가 사라지고, 연결된 사진이 준비됐으면 게시물 상세가 열린다. 읽음 상태는 이 기기에 로그인한 관리자 계정별로 저장한다. 알림 화면에서 뒤로 가면 직전 탭으로 돌아간다.
- **분실물** 목록에는 룸, 남아 있음·회수 추정 상태와 해당 시각을 표시한다. 상세 상단에는 연결된 예약 번호·예약자와 예약 시간 범위를 두 줄로 표시한다. 최초 확인 시각과 회수 추정 시각은 각각 해당 사진 위에 표시한다. 회수가 추정되면 가방 미검출이 5초 확인된 빈 방 사진도 같은 상세에서 볼 수 있다.
- **사진**은 화면에 들어오거나 날짜를 바꿀 때 조회한다. 목록 맨 위에서 아래로 당겨 다시 조회할 수 있다. **분실물**과 **알림**은 각 화면을 보는 동안 약 2초마다 조회한다. 조회가 실패하면 짧은 안내를 표시한다.
