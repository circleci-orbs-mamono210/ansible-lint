# epel の短名と名前空間付き名を同じ候補で検査する

## v3.0.0 の6実行（#5623）

検証用ブランチ `5587` の同じ利用側コミットから、ジョブごとにクリーンなチェックアウトを用意する。
ワークフローは `short-name-v3` のみ。通常の build、Molecule、本番の設定は実行しない。
各経路は既定イメージを使い、`python` だけは checkout 直後に `candidate/install` を実行する。
6件とも `- candidate/execute` を引数なしで1回だけ呼ぶ。

| 区分 | default | python | 実行時の参照名 | lint 前の自己 role 配置 | 期待する診断・解決先と実終了値 |
| --- | --- | --- | --- | --- | --- |
| 対照 A | short-default-a | short-python-a | epel | なし | converge.yml 8行目の短名未発見1件、2 |
| 対照 B | short-default-b | short-python-b | mamono210.epel | なし | 作業中のチェックアウト、0 |
| 独立 | short-default-preinstall | short-python-preinstall | mamono210.epel | 利用側が1回 | 作業中のチェックアウト、0 |

A の診断はこの入力での `syntax-check[specific]` に限る。検証側が実終了値と診断の両方を確認する。
B と独立ジョブの診断は0件。独立2件は対照4件の欠落を補わない。

## 生成元と ZIP の照合

設定生成の原本は epel の `747af654d2a2e05c1cfabce9c0b79b2a1eae3650` にある
`.circleci/config.yml`。ハッシュを照合し、その版宣言を使う。既存ジョブや候補は引き継がない。
role の比較元は `f8a2fbeb5843df6532f6d9eed2c45b2c94854c3d`。こちらには既に旧候補があるため、
設定へ再挿入せず、ZIP 内の設定で置き換える。

Orb の候補コミットのルートで、同じパイプラインの
`omitted-roles/evidence.py pack` が通常の注入用 pack から作ったディレクトリを使用する。
`PACK` は `pack.json`、`caller.yml`、`orb.yml` がそろった場所、`ZIP` は出力先。
Python と PyYAML が必要。既存 ZIP の再照合には2行目だけを使う。

```bash
python3 -B .circleci/short-name/bundle.py "$PACK" "$ZIP" --target-release 3.0.0
python3 -B .circleci/short-name/bundle.py "$PACK" "$ZIP" --target-release 3.0.0 --check
```

オフラインではどちらにも `--base-config "$BASE_CONFIG"` を追加し、設定原本を指定できる。
生成後に6ファイルの過不足・重複・内容を検査し、設定から取り出した内部 YAML の末尾の空行まで原本と照合する。
`.circleci/short-name/source.json` は Orb の完全 SHA、src ツリー、パイプライン、
pack ワークフロー、ジョブ、アーカイブ・YAML・設定・スクリプトの各 SHA-256 を記録する。
ZIP 内の role.py は Orb 側の role_v3.py。inputs.py は固定入力を検査する。
observer.py と probe.py は #5622 の `35a3025243b03c2e90c92403557104c7f2b60da1` のバイト列を使う。
2ファイルが変わった場合は C2 と C4 を再検証し、確認した版とハッシュを更新する。

## 利用側の検証ブランチでの適用

1. 上記の照合を通った統合候補を使用する。試作用 ZIP と旧版の ZIP は適用しない。
2. epel の `5587` を比較元の完全 SHA から用意し、未コミットの変更がないことを確認する。
   同じブランチで候補を更新する場合も比較元との差分は検証用の `.circleci/` 内に限定する。
3. epel のルートで `unzip -o "$ZIP"` を実行する。設定1件と `.circleci/short-name/` の5件を確認する。
   変更はこの6ファイルだけを対象とし、`molecule/default/converge.yml` は短名のままコミットする。
   比較元との `git diff --stat f8a2fbeb5843df6532f6d9eed2c45b2c94854c3d HEAD` と `git rev-parse HEAD` を残す。
4. 利用側の検証実行時に `5587` を push し、利用側の完全 SHA、pipeline、workflow、6件のジョブと
   各 Artifacts の `short-name/` を保存する。検証用設定は本番ブランチに取り込まない。

## 観測内容と再検査

`prepare` は HEAD と実ファイルを照合した後、B と独立ジョブだけで
`molecule/default/converge.yml` の8行目を `- epel` から `- mamono210.epel` に変える。
`context.json`、`before.json`、`after.json` に差分、シナリオと他8ファイルのハッシュ、実効設定と探索先を残す。
独立ジョブの `preinstall` はツール準備後、execute の前に利用側のリポジトリと完全 SHA を指定して
自己 role を配置する。配置物の全ファイルは利用側コミット（入力 A）と照合する。検査する作業ツリーは入力 B。
`consumer.json` に配置の記録が残る。探索先は変更しない。

`events.jsonl`、`lint-exit`、`result.json` で診断、実終了値、解決先を確認できる。
次の1行目で生成と入力のオフライン試験を行う。2行目では照合済み ZIP と1ジョブ分の展開済み記録を指定し、
元の判定の再現と不正記録の拒否を検査する。ジョブごとに `WORK` を変えて実行する。

```bash
python3 -B -m unittest discover -s .circleci/short-name -v
python3 -B .circleci/short-name/check_observation.py "$ZIP" "$WORK"
```

## 同じ候補の公開前判定

Orb 側の `release-gate` が成功したら、同じ pipeline の `omitted-pack` から
`short-name/epel-5587.zip` を取得する。上記の手順で ZIP を検査し、epel の `5587` に適用する。
設定と観測コードだけをコミットし、A・B・事前配置の6ジョブが終わるまで待つ。
A は lint が終了 `2` となり、短名未発見だけを検出したときに検証ジョブが成功する。

両リポジトリで、検査したコミットの `git rev-parse HEAD` と CircleCI の pipeline 番号を控える。
同じブランチへの次の push や、別の pipeline の成功記録を混ぜない。

| 環境変数 | 値 |
| --- | --- |
| `ORB_SHA` | ZIP を生成した ansible-lint の40桁のコミット SHA |
| `ORB_PIPELINE` | その Orb のブランチ pipeline 番号 |
| `ROLE_SHA` | ZIP の6ファイルを適用した epel の40桁のコミット SHA |
| `ROLE_PIPELINE` | その epel の `5587` の pipeline 番号 |

Orb 候補をチェックアウトしたリポジトリのルートで実行する。
Git の履歴には #5620 の採用コミット `c2f8624f7d93be8715f62e666bd068892af2de6c` が必要。
Python 3、PyYAML、Git と、GitHub・CircleCI の公開 API と Artifacts への読み取りアクセスを使う。
設定の再送信、ジョブ起動、タグ付与、公開は行わない。

```bash
test "$(git rev-parse HEAD)" = "$ORB_SHA" &&
python3 -B .circleci/release_decision.py \
  --orb-commit "$ORB_SHA" --orb-pipeline "$ORB_PIPELINE" \
  --role-commit "$ROLE_SHA" --role-pipeline "$ROLE_PIPELINE" \
  > decision.json
```

同名の workflow を再実行した場合は `--orb-workflow` に `test-deploy`、
`--role-workflow` に `short-name-v3` の UUID を指定する。`lint-pack` は
`release-gate` が使った回を選ぶ。`--pack-workflow` を指定した場合も同じ UUID が必要。
再照合時は同じ4入力と選択した UUID を使い、前回の `decision.json` を別名で保存しておく。

| 照合箇所 | 確認する内容 |
| --- | --- |
| `orb_gate` | 両 workflow の必須ジョブ、公開判定、比較結果と文書。注入用と公開用のアーカイブは別々に照合し、両方の内部 `orb.yml` が全バイト一致することを確認する。 |
| `orb_gate.producer` | 注入用の commit、src ツリー、pipeline、workflow、pack ジョブ、アーカイブと内部 YAML の SHA-256。続行設定と ZIP も同じ生成元に結び付ける。 |
| `role_evidence.groups` | `control` は両経路の A・B 各1件で計4件、`independent` は両経路の事前配置各1件で計2件。別々のジョブ番号を必要とする。 |
| `role_evidence.jobs` | epel の commit、実際に受け取った設定と埋め込み YAML、展開後の手順、入力のハッシュと差分、診断、終了値、導入元、解決先。各ジョブの原記録から判定を再計算する。 |

事前配置のコピーは `ROLE_SHA` の Git ツリー（短名の A）に一致し、lint が読む
`converge.yml` は名前空間付きの B と一致する必要がある。B と独立ジョブの解決先は
どちらも当該ジョブのチェックアウトで、事前配置先ではない。

- 終了 `0` で `decision` が `eligible-for-human-approval` なら、人間の公開判断に進める。
  これだけで公開承認は成立しない。
- 終了 `1` で `withheld` なら `reason` を確認する。欠落・重複・失敗・スキップや別の候補・
  ジョブの混入、取得不能の場合は保留する。参照した SHA、pipeline 番号、workflow UUID と
  Artifacts を確認し、同じ入力で再照合する。判定結果を取得できない場合も保留する。

移行例の `molecule test`（#5629）は別途記録する。実施の有無や成否は判定に含めない。
Orb 側のシナリオ依存を調べる既存回帰 `python-molecule-test` は引き続き必須。

## オフラインでの異常系の確認

上記の `unittest discover` は保存済みの試作 pack と合成した6件の記録を使う。
各ジョブの欠落・重複・失敗・スキップ、別の診断・解決先、異なる事前配置 revision、
入力や実行 YAML の変更、片側だけの成功を試す。この試験の成功は実測の代用にはならない。

## v2.1.0 の記録

旧キー省略・明示の4件を再照合するときは [v2.1.0 の判定処理](https://github.com/circleci-orbs-mamono210/ansible-lint/blob/111101f9cf9b8df0dc9c4e556a68abac115d4839/.circleci/release_decision.py)
をその版のチェックアウトで使う。v3 の判定は旧版の workflow と4件の記録を拒否する。
