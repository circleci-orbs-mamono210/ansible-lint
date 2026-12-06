# #5587　epel の短名で自己 role の導入を比較する

`ansible-roles-mamono210/epel` の `molecule/default/converge.yml` は role を短名 `epel` で参照する。`meta/main.yml` の `author: mamono210` と `role_name: epel` から作られる既定の名前は `mamono210.epel`。role のメタデータ、シナリオ、依存関係は4ジョブ共通。

| ジョブ | 公開コマンドの呼び出し | lint 前の自己 role 導入 | シナリオと実終了コード |
| --- | --- | --- | --- |
| short-default-omitted | default → execute | 0回 | epel 未発見、2 |
| short-default-explicit | default → execute | 1回 | 対象コミットの epel を解決、0 |
| short-python-omitted | python → install → execute | 0回 | epel 未発見、2 |
| short-python-explicit | python → install → execute | 1回 | 対象コミットの epel を解決、0 |

省略条件は `candidate/execute` を引数なしで呼ぶ。明示条件で渡すキーは `molecule_role_test: true` だけ。各ジョブは独立した標準 executor で、リポジトリのルートから実際の `ansible-lint` を引数なしで実行する。

## ZIP を適用する

1. Orb のブランチ `5586` のコミット `00c20abe762a5afe004ce845fc2a2513badbae7d` を起点にブランチ `5587` を作る。リポジトリ直下で `unzip ansible-lint-5587.zip` を実行し、上書き確認に `A` を入力する。`.circleci/` の差分をコミットして push する。
2. この Orb コミットを試す場合は、成功した Orb パイプラインの `test-deploy → omitted-pack → Artifacts → short-name/epel-5587.zip` を使う。同梱配布の初回用 `epel-5587.zip` は #5586 の Orb パイプライン #112、通常 pack ジョブ #1562 の成果物を固定している。同じ YAML でも出荷元のコミット・パイプライン・ジョブは個別に記録する。
3. `epel` の `main` のコミット `747af654d2a2e05c1cfabce9c0b79b2a1eae3650` を起点にブランチ `5587` を作る。リポジトリ直下で選んだ `unzip epel-5587.zip` を実行し、上書き確認に `A` を入力する。`.circleci/config.yml` と `.circleci/short-name/` をコミットして push する。すでにこの試験用ブランチがある場合は、次の候補の ZIP を同じ場所に上書きして新しいコミットを作る。
4. `epel` の `short-name-5587` ワークフローで4ジョブが終了したら、epel のパイプライン番号と実際に push した40桁のコミット SHA を控える。各ジョブの Artifacts にある `short-name/` で、起動前・実行時の記録、検査ファイル、Galaxy の引数、終了コードを確認できる。

## Orb 側で照合する

同じ検証コードが入った Orb 作業ツリーで、Python 3.9 以上と PyYAML を使う。たとえば、初回用 ZIP と照合する場合は、epel 側の番号とコミットを環境変数に設定して次を実行する。

```bash
python3 .circleci/short-name/verify_short.py \
  --orb-pipeline 112 --orb-commit 00c20abe762a5afe004ce845fc2a2513badbae7d \
  --role-pipeline "$EPEL_PIPELINE_NUMBER" --role-commit "$EPEL_COMMIT"
```

Orb CI が生成した ZIP を使った場合は、`--orb-pipeline` と `--orb-commit` にその生成元の値を指定する。再実行で同名のワークフローが複数ある場合は、`--pack-workflow` または `--role-workflow` に該当 UUID を指定する。

照合は公開 API から通常 pack の実体、利用側 CI が実際に読み込んだ設定、4ジョブの生データを読み直す。明示側は導入直前・直後の記録、syntax-check が選んだ実パス、利用側 Git ツリーの全ファイルを突き合わせる。省略側には対象シナリオの短名未発見だけを許容する。全件一致すると JSON の `result` が `passed` になり、照合コマンドが 0 で終了する。
