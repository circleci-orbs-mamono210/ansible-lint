# #5585　試験用 Orb を epel の CI で検証する

Orb と role の両方でブランチ名を `5585` にする。Orb の基準は `80259f24c43af7ad48ccd455068c875913d5e52f`、検証用 role は `ansible-roles-mamono210/epel` の `747af654d2a2e05c1cfabce9c0b79b2a1eae3650` を使う。両方とも、実際に push したコミットの SHA と CircleCI のパイプライン番号を控える。

## 実行

1. `circleci-orbs-mamono210/ansible-lint` のルートで `unzip ansible-lint-5585.zip` を実行し、上書き確認に `A` を入力する。`.circleci/config.yml` と `.circleci/role-handoff/` をコミットして `5585` に push する。
2. CircleCI の `lint-pack → pack-role-handoff → Artifacts → role-handoff/epel-5585.zip` をダウンロードする。このジョブはチェックアウトしたコミットの `src/` を作業ディレクトリに複製し、lint 直前の観測を加えて `orb-tools/pack` を実行する。ZIP に入るのは、その実行の pack から取り出した YAML である。
3. 上記の基準コミットから作成した `epel` の `5585` ブランチで、リポジトリ直下から `unzip epel-5585.zip` を実行する。上書き確認には `A` を入力する。次の3ファイルを一緒にコミットし、`5585` に push する。

   - `.circleci/config.yml`
   - `.circleci/role-handoff-source.json`
   - `.circleci/role-handoff-observe.py`

4. `epel` の `handoff-5585` で `handoff-default` と `handoff-python` の結果を確認する。両方のジョブで実際の `ansible-lint` の終了コードが反映される。各ジョブの実測値は `Artifacts → role-handoff/observation.json` にある。
5. Orb 側のルートで次のコマンドを実行する。変数には手順1・3の実際のパイプライン番号と、それぞれの完全なコミット SHA を指定する。結果は標準出力に JSON で出る。ワークフローを再実行した場合は `--orb-workflow` または `--role-workflow` に対象の UUID を指定できる。

```bash
python3 .circleci/role-handoff/verify.py \
  --orb-pipeline "$ORB_PIPELINE_NUMBER" --orb-commit "$ORB_COMMIT" \
  --role-pipeline "$ROLE_PIPELINE_NUMBER" --role-commit "$ROLE_COMMIT"
```

## 照合と判定

| 結果 | 読み方 |
| --- | --- |
| `passed` | 同じ pack を実行した両ジョブが成功し、標準条件もすべて成立。終了コードは 0。 |
| `missing` | 必要なジョブまたは成果物が未到着。実行中のジョブは完了後に同じ番号で照合する。 |
| `failed` | ジョブが失敗・キャンセル、または標準条件が不成立。該当ジョブのステータスと観測記録を確認する。 |
| `wrong-candidate` | コミット、生成元、実行した設定、または YAML のハッシュが相違。対応する Orb ジョブが生成した ZIP を確認する。 |
| `ambiguous` / `unavailable` / `invalid-evidence` | 複数の実行、取得エラー、証拠の形式不備。該当する実行と記録を特定して照合し直す。 |

生成元は `producer.json` と `test-pack.tar.gz`。照合にはアーカイブの `./orb.yml`、CircleCI が受け取った role 側の設定原文、両ジョブがチェックアウトから読んだ埋め込み YAML を使う。インデントを外したバイト列は最終改行まで比較する。pack 本体には Orb のコミット・パイプライン ID・ジョブ番号が入る。GitHub と CircleCI の公開読み取りで照合できる。

`epel` の role 本体は基準コミットのまま使用する。`molecule_role_test: true` による事前導入後、lint 起動直前に Git の URL・SHA・ルート、4環境変数の未設定／空／設定、実効 `ansible.cfg` と role 探索先、lint の依存導入・オンライン設定、依存元 Git への到達を観測する。生成した pack のインデントだけは、埋め込み部分に限定して yamllint の整形検査から除いている。

標準条件が崩れた場合は `observation.json` の `checks` と実測値、失敗ジョブの URL を記録する。標準環境の修正と保証範囲の見直しのどちらを選ぶかは、この記録を基に判断する。短名がどの実体に解決されたかの本検証は #5587 が担当する。

判定ロジックの再確認には `python3 .circleci/role-handoff/test_verify.py` を使う。実際の受け渡しの証拠は、手順5で対象パイプラインを指定して得られる。
