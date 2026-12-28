# ドア・エレベーター・区域

[ROS 2 で使う](use-ros2.md)の一部。自動ドアとエレベーターを ROS 2 から動かし、立ち入り禁止と速度制限の区域を Nav2 に伝える。

## 自動ドア

シーンに自動ドア(`style: "auto_sliding"`の開口)があると、**既定では、ロボットが約 3 m まで近づくと自動で開き、離れると閉まる**。ROS 2 から何も呼ばなくてよい。

- 開くのは、ドアのセンサー(開口の`sensor`、既定は両側 1.0 m)に人や物が入ったときと、ロボットが出入口から`door_range`(既定 3 m)以内にいるとき。`door_range`は launch の引数で、ロボットだけを見る。通り抜けない場合も、近くにいる間は開いたままになる。
- `door_range`があるのは、センサーだけだと Nav2 が通れないため。Nav2 は 2.5 m 以内の障害物を地図に入れる(`obstacle_max_range`)ので、閉じたドアを壁とみなし、センサーに届く前に「経路が無い」と言って止まる。`obstacle_max_range`を変えるときは、`door_range`をそれより大きくする。
- `door_range:=0`で、センサーだけで開く動きになる。
- 家具などがセンサーの範囲に置いてあると、ドアは開いたままになる。

ROS 2 から開け閉めしたいときのために、Isaac Sim がドアごとに次を出す。`<id>`はドアの prim 名で、開口の id の記号を`_`に替えたもの(`entry-1`なら`entry_1`)。開口の id は英字で始まる ASCII にする。それ以外は名前が`_`で始まり、`ros2 service list`に出なくなる。

| 名前 | 型 | 内容 |
|---|---|---|
| `/doors/<id>/open` | サービス`std_srvs/srv/SetBool` | `true`で開けたまま、`false`で閉めたままにする。近くに何があっても変わらない |
| `/doors/<id>/auto` | サービス`std_srvs/srv/Trigger` | 近づくと開く動き(起動したときの状態)に戻す |
| `/doors/<id>/position` | トピック`std_msgs/msg/Float32` | シミュレーションの時刻で 10 Hz。0 が全閉、1 が全開。2 枚のうち開きの小さいほう |

![TurtleBot3 が自動ドアへ走り、目の前でドアが閉まって手前で待ち、開くと通り抜ける](images/ros2_door.gif)

動画は、テストのシナリオがロボットの目の前でドアを閉め、約 10 秒後に開ける例([ros2/examples/scenario_execution](https://github.com/atinfinity/agentic-sim-world-gen/blob/main/ros2/examples/scenario_execution/README.md))。下のグラフは、左がドアの開き(`position`)、右がロボットからドアまでの距離。

```bash
ros2 service list | grep doors
ros2 service call /doors/entry_1/open std_srvs/srv/SetBool "{data: true}"
ros2 topic echo /doors/entry_1/position
ros2 service call /doors/entry_1/auto std_srvs/srv/Trigger
```

- サービスは指示を受けたところで返る。ドアが動き終わるまでシミュレーションの時刻で約 1 秒かかる(幅 1.5 m のドア)ので、`position`を見て待つ。
- `false`は挟み込みを見ない。ドアの間にロボットがいても、閉まろうとして押す。
- この機能より前に作ったパッケージには入っていない。`ros2-pkg`を実行し直す。

## エレベーターで別の階へ行く

できあがったシーンを階として積み、エレベーターでつなぐ。Nav2 で走るロボットが、かごを呼んで乗り、別の階の場所まで行ける。例は`examples/two_floors/`。

![建物の断面とエレベーター前のカメラ。TurtleBot3 が 1 階でかごに乗り、2 階で降りて目的地へ行き、1 階へ戻る](images/ros2_elevator.gif)

動画は 1 階から 2 階へ行って戻るところ(4 倍速)。左は手前の壁を隠した建物の断面、右はエレベーターの前のカメラ。

1. 階ごとに 1 つのシーンを作る。外に面した壁に、どの階でも同じ位置・同じ大きさのエレベーターの扉を置く(`id`も同じにする)。

    ```json
    {"id": "lift", "kind": "door", "wall": "east", "offset": 2.5, "width": 0.9, "height": 2.1, "style": "elevator", "car": [1.4, 1.4]}
    ```

    `car`はかごの内側の幅と奥行き。かごは壁の外側に付くので、その場所をほかの階の部屋がふさいでいるとエラーになる。

2. 階の並びを`building.json`に、下の階から書く。`height`(その階の床から次の階の床まで)は、省くと部屋の高さから決まる。

    ```json
    {"name": "two_floors", "start": "F1", "floors": [{"name": "F1", "scene": "f1"}, {"name": "F2", "scene": "f2"}]}
    ```

3. 全部の階を`compose`・`nav-map`し、始める階(`start`)にロボットを置いて、`building`を実行する。

    ```bash
    cp -r examples/two_floors out/two_floors
    for f in f1 f2; do
      uv run agentic-sim-world-gen resolve out/two_floors/$f.json -o out/two_floors/$f
      uv run agentic-sim-world-gen compose out/two_floors/$f
      uv run agentic-sim-world-gen nav-map out/two_floors/$f
    done
    uv run agentic-sim-world-gen add-robot out/two_floors/f1 --pose=1.5,1.5,0
    uv run agentic-sim-world-gen building out/two_floors
    ```

    `building.usda`、`ros/`、`ros2_pkg/two_floors/`(階ごとの地図と`go_to_floor.py`)ができる。階のシーンを直したら`building`もやり直す。MCP では`make_building`。

4. `colcon build`して起動し、行き先を階と場所で指定する。

    ```bash
    ros2 launch two_floors bringup.launch.py isaac_python:=<isaac venv>/bin/python
    ros2 run two_floors go_to_floor.py F2 --place dock_shelf      # nav/places.json の場所
    ros2 run two_floors go_to_floor.py F1 --pose 1.5 1.5 180      # x y yaw_deg
    ```

    `ros-jazzy-nav2-simple-commander`が要る(`rosdep install`で入る)。

`go_to_floor.py`は、扉の前へ走る → かごを呼ぶ → 乗る → 行き先の階を指示する → 着いたら地図を切り替える → 目的地へ走る、の順に動く。着いたら終了コードは 0。何度も走らせて着いた回数と時間を調べるには[`nav2_floors_eval`](use-ros2-experiments.md#階をまたぐ走行をくり返して評価する)を使う。

自分のプログラムから動かすときは次を使う。

| 名前 | 型 | 内容 |
|---|---|---|
| `/elevators/<id>/<階>/call` | サービス`std_srvs/Trigger` | その階へかごを呼ぶ。乗ってから呼べば行き先の指示になる。移動中に別の階を呼ぶと断られる(`success: false`) |
| `/elevators/<id>/status` | トピック`std_msgs/String`(JSON) | sim 時間で 10 Hz。`floor`・`target`・`phase`(`idle`・`opening`・`open`・`closing`・`moving`)・`door`(0〜1)・`robot_floor`・`robot_in_car` |

- 扉は、次に別の階へ呼ばれるまで開いたまま。出入口に何かある間は閉まらない。
- 地図の座標は全部の階で共通なので、階を移っても自己位置は変わらない。切り替えるのは地図(`/map_server/load_map`)だけで、`/initialpose`は送らない。
- `nav2_simple_commander`の`waitUntilNav2Active()`をそのまま呼ぶと、初期姿勢 (0, 0, 0) を何度も送って自己位置が壊れる。`localizer="map_server"`を渡す。
- 自動ドアの名前には階が付く(`/doors/F1_entry_1/open`)。
- `/reset_pose`はかごを動かさない。始める階にかごがあるときに使う。
- 階の立ち入り禁止と速度制限のマスクは、建物のパッケージには入らない。
- 敷居は部屋の床・かごの床と同じ高さ。区画ごとの床(`Zone.floor`。玄関など名前から自動で決まる床も含む)や床のエリア(`floor_areas`)がある部屋では、扉の下に 1 mm 以上の段差が残る。TurtleBot3 はこの段差で前へ傾くことがある。

## 立ち入り禁止と速度制限

ロボットに入ってほしくない区域や、速度を落とさせたい区域がシーンにあると、`nav-map`が Nav2 の costmap filter 用のマスクを`nav/`に書き、`ros2-pkg`が起動に組み込む。どちらも無いシーンでは何も変わらない。

- 立ち入り禁止(keepout): 屋外の部屋の`areas`のうち、物を置かない区域(`road`・`water`と、`keep_clear: true`のもの)。`crosswalk`は除く(歩道どうしを渡れるように)。
- 速度制限: 間取りの`zones`か屋外の`areas`に`speed_limit`(m/s、0 より大きく 1.0 以下)を書く。重なる所は小さいほう。ロボットの最高速度(TurtleBot3 Burger は 0.22 m/s、Nova Carter は 0.5 m/s)より大きい値は書かない(`ros2-pkg`が warning を出す)。0.1 以上にする(Nav2 の設定は 10 秒で 0.5 m 進まないと止まったとみなすので、0.05 m/s 以下では走りきれない)。
- 室内の部屋の地図は壁までなので、部屋の外(`site`)の区域は使わない。

![rviz2 の地図。上の青紫の帯が速度制限、縦の桃色の帯が立ち入り禁止で、緑の経路は桃色の帯を避けている](images/ros2_masks.png)

rviz2 で見たマスク。青紫の帯が速度制限(0.1 m/s)、桃色の帯が立ち入り禁止。経路(緑)は桃色の帯を避けて通る。書き出した rviz2 の設定にマスクの表示は無いので、見るときは`/keepout_filter_mask`と`/speed_filter_mask`を Map の表示として足す。

| ファイル | 内容 |
|---|---|
| `nav/keepout_mask.pgm`、`.yaml` | 地図と同じ大きさ・原点・解像度。禁止区域は 0、ほかは 254 |
| `nav/speed_mask.pgm`、`.yaml` | `mode: raw`。値は速度制限の 100 倍(0.1 m/s なら 10)、制限なしは 0 |

- `nav2:=true`のとき、launch がマスクごとに`map_server`と`costmap_filter_info_server`を起動する。
- 禁止区域は costmap で壁と同じように膨らむので、経路は区域の縁から離れて通る。いまの速度制限は`/speed_limit`に出る。
- 出発点や目的地が禁止区域の中にあると、`nav-map`が warning を出す。Nav2 はそこへ行かない。
- シーンの区域を変えたら`nav-map`と`ros2-pkg`をやり直し、ビルドし直す。
