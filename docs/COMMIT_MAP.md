# Commit map: the history rewrite of 2026-12-16

On 2026-12-16 the messages of our commits on `feature/NeurIPS-2027-changes`
(those not on upstream's default branch: 316 in AIOS, 194 in Cerebrum) were
rewritten with `git filter-repo` to remove one line from each, the
`Co-Authored-By:` trailer naming Claude, which we no longer want in the
history. Nothing else changed: every commit keeps its tree, author,
committer and dates, and the 29 tags of each repository that named a
rewritten commit name its new one, with their messages and dates. A commit's
hash covers its message and its parents, so every hash changed. **Hashes
recorded before the rewrite are the old ones**: in results files
(`git_commit`, `kernel_git_commit`, `commits`), in the archives of
`repo-artifacts/`, in the other documents of both repositories and in the
bodies of the commit messages themselves. They were left as they are, a
record; look them up here. The old history is in
`repo-artifacts/history-backup-2026-12-16/`, a git bundle of each repository
with its SHA-256, beside these maps as plain files.

To resolve a hash, abbreviated or not: `grep '^<hash>' docs/COMMIT_MAP.md`.
Each line is the old hash, the new hash and the commit's subject, oldest
first.

## AIOS: 316 commits

```text
6cc55ed47f72a3e1c711ab019e561fe6050627c7 309be108478e2f137dd9a3e523c83d6e07a49cac feat(memory): single kernel retrieval path for injection and SDK search
3ca3b271743f69835a45cb849a744e79bf625710 7c648d1ba47ef10cad330bcb39de3e9ae6969a18 fix(memory): route conversation writes through the kernel; owner-only update and delete
19c3ea95d69a050e4ef080f19fecc17db4286964 815593bd8950987161197faae72c5e256159bd10 docs: pre-register the kernel_shared re-validation criterion
672665e075301d310a9220e0527f34900b40ecff da0feb2ae400d836be7d3f0a1dc3188b40e68459 chore(benchmark): amend the re-validation for a GPT-4o re-run
cb6df45d86a4e1825dda7a6aff1aa118cf2bc926 7fb6353cd913efbc3c81b56e50f1bf13aab85abd chore(benchmark): re-validate kernel_shared and mem0_default on neurips-subtask-02
1667c2f6e0920847a146e2699ec6a7383bfbe729 ce1e136e7bebbacdfd276069e1a4bfa3fee242fd refactor(benchmark): rename mem0_default to kernel_private; condition-neutral judge prompt v2
d3bed5ac3eaee54c7e6752895035571fdd15885a fdaf95237603458a3b09b9caefcd76222c4cc21b feat(memory): provider contract with scored search; Chroma in-house provider; update stamping
d7d86822fca64ba6216a9265a59a967145d04ae8 634744ffd6bc6c9d057832652dff6b121428e786 fix(scripts): bash 3.2 quoting in run_provider_smoke.sh
9f06018fed215a631dd38f47c9ee6c537497ff02 edc7cd7ae6bcc73cb95aed272298eb88fdd8e0e3 fix(scripts): skip the Mem0 LLM sync check on providers without an LLM
765f91cdf772f61b1924a6e8248389f08318c1c3 8cc8a4de989808423c6d665a1ec00aca83e7438d chore(benchmark): 30-trial provider smoke on Mem0 and in-house for neurips-subtask-05
e29e9dabebc223137dd88a41732e8f5d81920d1d fca61637773a3d39a8f30f55e412a259161c0dd8 docs: native agent-managed usage spec and Mem0 extraction check
0c59a28c0bd77af940ee22ccc8ec0f0b7dce52fa be3b6dc6a266e7e3cfbaba58597ba51e71c756dc feat(benchmark): native agent-managed conditions for Mem0 and in-house backends
4d89763fb0341a793d2587e6afac493c017b336b 4078d567696a10c313e4231367b58468ece7fbcc chore(benchmark): 30-trial native smokes for neurips-subtask-06
5f61bff9a5b4684eb8295e86e39ba76502feade4 d6f568d5f84d97a4c202ec4fbd5545712f59a845 feat(benchmark): per-trial token, backend-LLM, and latency-breakdown instrumentation
7338fb343eed772400083232d1c33f8693950069 8faf97e3bb3c9bcca78818f45f2c5b21922fa9dc chore(benchmark): 10-trial cost check for neurips-subtask-07
99d9c70a58e48ae5995b57d57ab56362c65e8a56 2b44ddffbaa7e3b91394e24edaa8f6cd0dac91d0 docs: replicated-logic condition definition and its three inherent differences
149aa7d8a33b952e325ab3f581237b674b91cd61 00662277fd3b46f6d5c1ac17365787c8a656377a feat(memory): extract memory pipeline library; replicated-logic locus condition
5eed327200621ea1acd2d6182bc748abcd573383 9007950261b85f2b376813fd7489481a0bf5af88 chore(benchmark): 30-trial locus smoke for neurips-subtask-08
c953fad21b0666ac4fa5f59023c28eb7bb51c7b7 eb779bb75f1e1ae1187b4e2da5fced2b4764a45b docs: Subtask 4b, judge retry-then-fail; close known issue 9
bcd45bef047ac68bff75503a6ac4405cb7929f5d 15934b386dd054c98d75c562f7164445577186fb feat(benchmark): fixed paired dataset; stored-content parity across loci; writer validation
7cc3774c715dc1245440c36b6bb5e8c70059810e a5319f1ca075ce7ccd2a9e5acde024861b1408f1 feat(memory): shared compact memory block; fixed decoding; mem0ai pinned
400cfe2f5ecdd73eb748a26a3e8d3ceb3655a665 b97ebf73a070da4363bdca8197c63dbe94cee6ea docs: Subtask 9d re-baseline, greedy judge, known issues
cf7a0820a169127430dc33689b24629c150ade70 53fb82ae913770ba1d514e3534981fbaad121d5b feat(memory): Mem0 extraction at fixed decoding
7d968a6115ae3a992c109f8df6fa5bbc1639d338 0654ca682587ddde3f6bbdefc1d35987e57f944f chore: pin chromadb 1.5.9 in both repos (closes known issue 30)
3ca7d2c5562eceb0fbcab4ac45cf05e6c3f16405 53fbda791c092ad26e5af6acf34e58b0edaee0da docs: heterogeneity dimension spec (before variant code)
709d0b4a27c208e80ec1c4bd4586c4f1c99b5d90 4612d962b79dc6ccb8657a350f65416e6876ebae feat(benchmark): heterogeneity dimension with grounded agent variants and judge-free leak/miss measures
da25e2ccaafd931501bc098ab111d8f846805e3e 8da215ba710f2b13ffab1866c89d7429b9a61a61 test: pilot drivers re-run cells with silent backend failures
6d6d6a424db00a498c5a857add1d5fe9391ba955 53ab50cd2273adf0d35a59cfc16bd55edd3cc899 docs: Subtask 10 heterogeneity check, silent-failure guard, known issues
d3370f4fef820599c9c680683bb9e1909b1dc545 4acdd11b160269af4324450db61c40438140ad4c fix(memory): hash long user ids into Mem0 collection names
ef05d66561a880727598da0f7b46e5894f2c9045 5b5a4bed2ccc9ba7e15048767629ed796c96137c exp(pilot): pre-register the locus x heterogeneity pilot
09067f4af75299b8ca88ef8165155cd3ebe5df2a 0ab4caf8d3f8bffb98f245d0870724bf50a68127 exp(pilot): pre-registered locus × heterogeneity pilot on pilot_v1
b5a37890623b4fecb77e92b9efadf126a8ea03ba f24d4f52621737df128ca699bd615a9a3975ca5a docs: memories_missing withheld/lost split and the pilot's kernel misses
a0ebe26d6529606328c629bc31b7a8f6d7c4e6a4 c41c53179397108eba6d2b1c4579d4f84fc329b7 docs: benchmark v2 spec (before generator code)
50567bfffdd0dc2a2e92d141ff3c50c8ee1b4e9a a1faca8a33accc5015d7af3841bbd73fe834a391 fix(llm): pass Ollama num_ctx from llms.context_window (closes known issue 29)
51bd5f96fb4a1145d81a60cc52f8536b640f7822 7eb84675d67bfe941085d727d969ec3e331c522b docs: benchmark v2 amendment 1, a 500-token budget (before the functional check)
828fde0e74e0f191a0bc29c37fc8d432bb5c4cea b23a655c82ea229b5e8d99360c6f9d9c4723ad3e feat(benchmark): accumulating multi-session benchmark v2 with recall, recency, contradiction, deletion and privacy probes
158c9365e91f7130bea40990dfd79315484c62bd 82967d9acbefd93da24e5cb58bc767e2caa26f88 docs: Subtask 14 functional check results and known issues 37-40
d0441c217c8a281be55a30905e23bafb57c7d8ec 2175707d511dcd0030b42e6d791846e2ae3d37dc docs: benchmark v2 amendment 2, dataset revision 2 and review fixes (before the code)
554a408ffd371a256c422b995e9d04031d222254 8b6028a48294884732fbaa173e8f2b463512e02d fix(memory): benchmark v2 amendment 2, listings wait for writes, retrieval errors reported
e3cdc52806171e7adfb8e83218d58bbe230b17c8 603939551782dbfae41bf74ac440f51464e5e908 fix(runtime): the kernel logs no secret from its configuration
208322c1bf5c8a1887e0a69df9e413dc086689de eb95aaa0ee6a2f1d4b673e2a3ebff19a96b98db9 docs: Subtask 14 revision-2 functional check, its verification, and corrections
e4f06694a2263c048f5db433fcdf790ad8f25141 005cc822c715bbdb39a88babe9bc3d05e3814c45 docs: Subtask 14 smoke on revision 2 (s14b), its readings and reviews
78c073c8372c5e213662ea871045b47e5e969121 7e307b73f7d3d9fa818cb367436412cc246e9b88 docs: native Mem0 ranking evidence (Subtask 15, step 0 A)
458b040a99f5cddd97a6dea635323986975543c2 159f200e06601e98fbaac3e9b6901f47167777d1 docs: benchmark v2 amendment 3, probes write nothing, budget 300, revision 3
ea1a309675169de704a50accd742efc96f2a9f18 0aeb748f8b3705274396bd16a87f983aeaf44d2a feat(scripts): v2 runs inject without extracting, at a 300-token budget
773077faffd8c3db3bdc5b79ef292f2bfe09cea6 b983372442c39214771d5ac7ecce7cfe7b330e33 docs: benchmark v2 amendment 3, settled during implementation
38696f3910c0a3139df1e93cc690399be4a0978b 2600d1287dd5664db871e1e9f24eba636eecc9fd docs: rewrap a line of benchmark v2 amendment 3
cf7c42f1d3c72593c3413813f264598f4cc9b6f9 de39218f190fbb403226a00ff59799297d98a127 docs: Subtask 15 step 0 B, the amended functional check (f15a)
a65f441264d005a521a0469b610014adb15cfa2f ed3eb29e7222ed28c8c3057eef64855a9163b515 docs: deletion and supersession spec (Subtask 15 step 1, for review)
d0bfb297186ad37900c105a634ee80f0c69a097c 5842d251893ca8bf1d24023448f0c97ad2d3bad2 docs: deletion and supersession settled; benchmark v2 amendment 4
a610dcd70ff7f902a237142971ed6c2d66f4545f 2b64aa060e9c7dd58ac256c3c378515e50e7bb81 feat(memory): complete deletion and supersession (Subtask 15 step 1)
9b3e1dbca7cd9c4b386a52645cdc11ec323cfd7e ef4534b3e5aa53406097a4aa15bd32e108002f1a feat(scripts): v2 runs with supersession and the new controls
210aa58c1968bb374f714f78b2872fa0bd4875f2 7bc1ddc4e9e31c555e33312e52c0bba2c1f23b30 docs: deletion and supersession as built; the audit reads the store
945548e0748ce16df948a4482197b5d351406632 7378a9592b9400e3813c4bea43ef94a06472e271 docs: DEV_STATUS for Subtask 15 step 1's code, before its functional check
52bf9222db1d5792d7181d96d5c2f9041070b608 a8410886e5e0e471de3c211c08b34d440e280316 docs: DEV_STATUS for Subtask 15 step 1's functional check (f15b)
ef3fdc9ddff37c619565f71d015fb6142d39472e 85a33fb1524db12958c626cb8d65b80a288d4327 docs: the smoke's first attempt, and the extraction check a fold broke
1502f97d27114c24c31eb2780fe559988456c6a4 71ce8f56e19cff54dca713b032057ca4133ec8db docs: the step 1 smoke (s15b), and the analysis's two new readings
c814a5d9c405ec93b75e889b0056a2b091b51771 e567ae36dfad62cbec58870c3d79d7d40cafbcd8 fix: the review's library, kernel and driver fixes (Subtask 15)
b15f2dc1f2fe2a999a9dafff30942b3a433ac898 b8957cb116e789187f918e7aed59a190536c443c docs: the review's corrections to the Subtask 15 write-up
8db0b3532faa2d5232151814c179cdd64c89af20 d3becea863509862696e9270c099e8e2d6b05099 fix: the verification pass's fixes (Subtask 15)
72324e8aa521a21519f72b6eb203e13a41fcfffa 466f3aa24fdc29cb72c7a74ce1ea1bd51f148247 docs: the verification pass's corrections (Subtask 15)
28ac914625b5fdb4d6d3ce23d2b22f7e61d5086a a583c6992f2ed06f47b31c0b5fd49e8070e20c56 docs: the third verification pass's corrections (Subtask 15)
93d188c208e3d1f197e03159333eac3faebe942a 0f73a16b58d14a62cf7d895d1c7f66a3f28e439d docs: the mutation run on the final code (Subtask 15)
b42bb47c95f5fa9f5a86461e61a34663100fee8a 66e9af009a9c0233474365c4a6244660572e8d6e docs: Graphiti backend and native_graphiti, specified before code (Subtask 16)
17b674bb3d0f9745dec21a71629824d31da0b377 d5b5dbbe3ca8eb2c5854f535d6e4c14660e0861e feat(memory): Graphiti temporal-graph backend with native and kernel conditions
3063282c89e07bcd97b655e4b601bbe1abc785c2 270fe281511ed1693fb431df26b9d17c28ab9927 fix: the Graphiti risk check writes statements as the v2 writers do (Subtask 16)
58f0e37a81df29ab22566b024eadae6ed56b78bd fafb5bb8950388049e905f68c197ef3f501b911d fix(memory): Graphiti writes JSON as the user's message (Subtask 16)
3fafc0913c9a3bfd21679d8c9359406634ea18f0 df51d5ec5dc95b827ede32b1c0685118e566c83d docs: Amendment 5, a Graphiti write with no fact is a lost memory (Subtask 16)
15e76447522e50ad49f65b9e3d2f7f79fa2f3ddc 9875ed010799abcc00c400f0bac52dbcb2ceb359 docs: Amendment 5 covers a reply that named no fact; native Graphiti lists by agent_id (Subtask 16)
236dc99b323a751c05657194275479160faa9e9a fd3cfb71867fccce82e94003a0b53fee7a63c8a8 fix(memory): review fixes for the Graphiti backend (Subtask 16)
d9ca01fe5791508457fe29b796acfe3fa930734f 047de79c64f3e4f95a5b38c8684215490d1985e9 fix(memory): a Graphiti fact's newest claim first; v1 driver's 60 s barrier (Subtask 16)
32cea6737888570fc48e614808fadf1e52227985 26e7400c61b06408c8adcdd5c5ffe79da73f7d4b docs: Graphiti smokes, native evidence, cost and latency (Subtask 16)
2bbf567b464dd36f0883d29048399571d04cc653 5f01b6ec7acf83e1e39394d486ada0d9424fc199 docs: Graphiti replaces Zep in the provider docs and docstrings (Subtask 16)
789eb6714834d0c3498e13a395c7a397340cd684 a386d7a7e8f35e5f712b73c57846de37b9e2781f test: pin the Graphiti rules the mutation run found unpinned (Subtask 16)
483a80ffc48dacee70c90b17afeb852e305ef93f 151de127d0d2e49c3e8258a3af0ac8c7a81e9b0b docs: Subtask 16 done: the mutation run, test baselines, known issue 47
1c575bdc4c5ae788e22e8aab1a8b02a15deb4ba1 9aa578b00c6f5dae860d5bb3804ca3f1ed825f28 feat(benchmark): Amendment 6, k 30 so the budget limits a v2 block (Subtask 17, Decision 1)
649b78d2486f180a1bb5dfdda3b9871a395ce2ca c6620407829793059e2740a9151406cf9d198d43 docs: native Graphiti filters invalidated facts, with its sources (Subtask 17, Decision 2)
2c671bd496dd3ed0bc9f53c363871af7d16a5e1c d61d5639c17a5fad82d72e13c2161de651d38954 feat(security): no key value in kernel logs or test reports (Subtask 17, Decision 3)
612c989a71c2b6b58fb678b58f4eebf7b6435e68 088ab558de2264ce2f6e2b2edd1a21d09e5ceb3b feat(benchmark): METHODS in the pilot_v1 Graphiti driver (Subtask 17, Decision 2's re-run)
ca8d30700dbca4769d0ee51f1bf9f5c62f4f217f 8e1d3eb9711177662310628471fb921aa5d3fe3d feat(security): key fragments and every sink redacted; archive only through a key scan (Subtask 17)
067f38d5f5220aee4f831d47a77208451aea6407 2abaedf892684e800e5f0342015c90d1280c722e docs: Amendment 7, the re-verification's results, key hygiene and rule 7 (Subtask 17)
2bd7b2e315bfaa4fb4826ff4b007a9b83fbeacc1 874a69d2c25700a0fd971e4b4b843e51bd75f3e3 docs: the A-MEM backend spec and native_amem, before any provider code (Subtask 17)
13708eeda0b1bad263d9a402a0e134d431b8cecc a7d89618d2b7cb910efebc6f664c0fd6d6362977 feat(memory): A-MEM agentic-notes backend with native and kernel conditions
34833e7cb2f6c5686a580c68c4b4eef2d4bee222 35fbbe5c6a641925a0b6ba6cbcc2f1534cc3a12a fix(memory): review fixes for the A-MEM backend and redaction (Subtask 17)
a145a2603dfcaf11284f20f4c0657628761ab819 7b17a478d82d234198686575c41ea9c8eb8ee757 docs: the A-MEM functional check, the review and its fixes (Subtask 17)
f313180d67e6aab7350a2569240142b8169b42fe 742cec3f51f6c05d5cf4a150feec50a8805208dc docs: the block columns' label per table; A-MEM claims narrowed (Subtask 17)
14929542d52b7ec3d055adc96b8402f00bc37985 e87b80384cb989b78062c0dc2f3f6a7992699a00 docs: the A-MEM smokes' results; the verification pass (Subtask 17)
633371906aa0c2626206fba0e10ebcff762cc528 d1095e2430abe0901cf444ae7b1e14cd76bacb1f test: pin the rules Subtask 17's mutation run found unpinned
ec3c467ed5bed6c9065bd8396be28563ff0745a7 b7b91aa18d21646119129e3e3fb3f9caaf837714 test: the shared-stores test installs no usage logger
0b463a41cc479bfd1b3036496a3fd44a06d9ed50 d1f892aaa176ae2229214f036ef73c4cb6d894a5 docs: Subtask 17's mutation run, the final suites, known issue 51
1438e764d4f59a8ba15a2f15eccf5db6bac5efe0 56f3d18781b8b13528bd23b9141771042f33a953 fix(tests): test processes load no value of .env (known issue 51)
52880ace327878c629d5ebf3f519e620a8de0da1 96a80fb25bf12dda6ac37f08b3b8ee0c00a8feca docs: FULL_GRID.md, a stub for Subtask 23 with the judge-window plan
7053e0a6e4bc70edfd7fa2b99573f64f0e37f5b8 98cd58556a21d8f82fdaa110edd47770a02b141f docs: Subtask 18 housekeeping: open decision 6, known issues 49 and 51
67bc22617f0c231f8f8b02f03661535499be7b0e 9e727df9c7b0b17ca94293206dada2ced0c3f912 docs: STRESS_DIMENSIONS.md, Subtask 18's spec, before any code
23b97d1e0a5111325dbfd4b4630433c6236caef1 f3577800c133f41ae4280eca9b71845acd83dd38 docs: STRESS_DIMENSIONS.md: a flood copy keeps its source event (corrected before the code)
c389539f40813bd99d31e125affe8aac0a512f32 64d2d5ea7422fef6283e197704bdbde832309bc7 feat(benchmark): agent-count, concurrency, and faulty-agent stress dimensions; event-driven scheduler
d451801d1439622f0a759f11a8d93278431c5c7b 4967af61199e220a1b7b9086882eebb67b3b22e3 fix(benchmark): Subtask 18 review: forget commit times, a request pool, tests that bite
9daa060f5f00205f8f3df74cae1dea51a3953f1c 0f04aa01fd2d80b3c5104b054c2678f8f6d16409 docs: Subtask 18's write-up: the runs, the review, known issues 52 to 54, open decision 7
17a9f95a918dcbaef4955609a63cf490e6785381 787d9e6b461d2b6926f0d56d72ab39ef498e798b docs: Subtask 18's write-up, corrected on review
7655628e8fb812056b5374b5be4fc5fdf51fce51 95a5e87229e33e8c780e7ba90c9d2b6d19a0965e docs: DEV_STATUS: Subtask 18's verification pass, five wordings
49f53239b0431718d9d1c34946e92bd796defac7 bdcfbc00a15cc5507c7af724bf984592317668a9 test(memory): Subtask 18 mutation run: pin acceptance order, the drain, commit times, tokens
5d78c12c1886d3b6ef0245d1af75de46a25d5f67 7b165c334ae377855cfa50810db0c4f2552a5138 docs: Subtask 18's verification pass, mutation run and final suites; Subtask 18 done
4a6062d6e56942f9cfc87732a561e65eb975b9cd b2e8c48b9c566640e2f78f2c7a952d7c58793bd6 feat(memory): Amendment 9: a Mem0 write that stored nothing is a lost memory
a5661f6138c66d3c500bdd2f15d76ef2d04839e9 637214fa33fd99f2576bf447c9991961b82bdd4b docs: ABLATION.md: kernel ablation switches and their predictions, before the code
894ee06644b59709c7a04d99167d27db8fef6381 de4201051b106d8674614a99c4e91e687ad63ac1 feat(memory): unified kernel ablation switches with pre-registered per-component predictions
64bbbee6fc07beaa5c3b611e384ecdfada6610ac 2da6cacae3e060283116a814c114e843ba8d703c fix(memory): Subtask 19 code review: barrier bookkeeping, identity, the report
ce00c9ed25d26ede4d4586f3851d1c80601be2e6 e4ef3db985fa7ffb03a8de6796a4233c33ff64ba docs: Subtask 19's functional check and smoke
81199aad2f03bd80a8fdc26bea13ac67bf967b64 f2d9b6255c014b5d6762e36293dc48941ce9c313 docs: Subtask 19 write-up review: the barrier trace, the identity reference, the results
3a012fa0fd8a5ff49fc74ad8a354c687301744b2 0e98efa7fe24891df7b6b119dd35f2e5608b6a46 docs: Subtask 19: the write-up review's record
94c23854625c4df2e1fb73c4edf64ea3bcd53f00 d69a97fe1145da9eed206b22ad66e083a17bb5bc docs: Subtask 19 verification pass: no error; six wordings corrected
58395db8979e925e518c558ccf24cc20aa942f9e d7a4fe4b68aa60166cf08896049ff3f07aa50c3f test(memory): Subtask 19 mutation run: the bare switches, the consumer config's path, the driver's conditions
433e422f7b4277a38cc0be6e6ed95f2d96baee9e fe92ded510bec9b4b093eec273e7fd60dc0f03f9 docs: METRICS.md, every reported measure, with the judge's k rule written before the reliability study
ed9d955b90fac789e37ad01c2fd48cfb07901b49 aae9ea421e4e5be9e20a8a7eabf679e44b9884aa docs: Amendment 10, the judge-free decision probe, before its code
849fd09ce1e6551a5361fd85dd346816d2ecba0e e57411c6ef494c97fdb0c31a47c76db4240c5d42 feat(benchmark): the two judges in FULL_GRID, metrics in one module, the decision check's driver
20f2447d3a5863ffa0a57c095848a1641289d657 fe881e3b71f340a500e62e995bbdf03d4e837fdc docs: Subtask 20 review fixes; the decision check's in-house result and the no-memory check over every user
9f7f1091097145a4387c5210142b3c192aab29f8 f7c0ff5521784e72c68473889982a169b5e5959c docs: the no-memory check's result; the items without memory
d49afc988f493607efa9334892956e7a046151b0 f368adc864092b8005d168f88067f71c98ba0321 docs: Subtask 20 in DEV_STATUS; the decision check's default phases
980cbc5fac1170c1ba3cff49734fb824022100ca b26ec79a1312317cf4fce101d7d1e0948ea50117 docs: Subtask 20 closed: the primary judge, the decision check's Mem0 cells, the grid's letter rule
a0456c0fe481bb00e3d39ac1c55a2bde2311c82a ae398af31922fad613841963f669d3300a01cb80 docs: spend to date for the NeurIPS-2027 work
34b6cefa2c70785289a253b71d34bcf88dc59846 147d489edc943fd24d0c93b2af1a97b1522bd379 docs: GUARANTEES.md, the memory guarantees and their audit
1bb78f4bd5cc33322445cc939056044d389f4c67 5787a50cadfd51abc0a0cc8fb82e7ccfe409080a docs: GUARANTEES.md, reader fixes and two more checks
07706e2334d92287319c08a915991501859a9330 75d9185a1798fcfbd474faf23780a03d817b2d32 docs: GUARANTEES.md, how the Mem0 name replica ran; R1's deletion cell
0a6221f0a6c22576251a1061c3de031b7755b5db 62870a5ba36a560edbd02171d46a43c92886fce9 docs: GUARANTEES.md, the review's findings answered
f0a7b26871b9448c7ebae57af8f52d1a63c957ef 82e477af64a59aa025dd115c99e8e582e4f0985e docs: GUARANTEES.md, a second read after the review fixes
9a17786109b3d6e09829aa6937f6c870f8db4bde bd12f7fcb616dd10e0e00c3b4d9b6f5adfc79477 docs: GUARANTEES.md, deletion statement 5 and the R4 check restated
3ad52ad9b6debeafa4aaed6266dbec03ccbd85d0 6a0576bde232e6808f4940897a5a988c57253df2 docs: GUARANTEES.md, which reads wait, stated more exactly
eec34ea9afb6064e4ec7fca080f0671f134c9422 d9f1bb2c75822376f1ef60e33f1020a0d35eba3b docs: GUARANTEES.md, the tool route and W2's deletion cell
3c2fee9dda767044d93da25fc94e18145438db30 421f5174431fbc46a30d6fbb613fbf897d0f9c30 docs: merge spec/guarantees: GUARANTEES.md, the memory guarantees and their audit
ebbccb55c556241df72311cecbbcb39884c04a3a 536fcffcf56814f40c9b6d04c7c1f49c4c436ccb docs: paper notes, the findings so far
0670a8e460d7a2a652640340b0933fcc8a67b8cc 012bc38a5495f2153b5e25135a321f43c28ce1e4 docs: paper notes, a reader's pass
af03a9bec0dde4fd6f99c4bbe74eb773fa8229f1 e9b12a9c62fea9d111576cba34c179892b55dc1c docs: paper notes, what the reviews found
e0d584e03eed84daa32cf09be7981bdfaf8f281e 3eb88e4380f5372b904902a438cbef29734a3818 docs: paper notes, native outcomes under floods
c3c4913244fef8565230210276cf040b7b1e8ef2 56f4934444a4550ac36d46b9fed09dd5f33847e5 docs: paper notes, C1.7 says rows, not values
6e9e95958547416d8c9121766bc25e19ce570840 88712ac2a7e09c09c5df5371caa5c1ce61147b9e docs: paper notes, fixes from the review
e8eef8a414d276a180a55f09f8f94dea26d3b745 717cb847f42a15eedd0da3e44f9d57f7b6dcd134 docs: paper notes, a reading pass after the review fixes
2045618785b42e78a267a25c54b6417350c63257 01eaa9224d2d6f82344cf1d9cbd232c37c61ec75 docs: paper notes, p9d's Mem0 decoding in C1.2
c7487198ab5f692b8969dc62c1a33fc810773f01 9d2075fcf353de7f7814af2f430c4acc8da728ac docs: paper notes, the locus smoke's rule and trigger told apart
dc1de20ef99af595eb2440d72e06e1229bd31381 6529cdb3a3abaf15acde1c96474e08fa7ba5d11a docs: merge spec/paper-notes: PAPER_NOTES.md, the findings so far
f438fe566615675159ccdad3e32eb58d65302076 45b419c6db427883c4acd88bbe0d0ffd6b73d212 docs: related-work notes, part (a)
e798a1b950f6283e596fe9ad3da9b9d384697e1e f924b4f26a6ba8d38a2ede99cfaad8189fc966da docs: related-work notes, part (b) and the closing sections
0ff3624fca43a4398c80dc87c97507da3a6b42dd 9a5d60411c11b366372dae0ff457b8027f97cc5d docs: related-work notes, a reader's pass
27c40371f61e5c6ce617d2a83118955f3c1e7291 09f5d18824034f163711e7ecf6d08ed2375b6947 docs: related-work notes, the access-date note
6af059533d7f220af243d2cbdf7395e9db24fed6 7cbd51da4c28081862c61ff4503ec3697ca7047c docs: related-work notes, the review's fixes
0d3c8c38d1c23563f80495e70e5dcda959f694b9 a11e31cc643b153baea8fd674efb4be8490532cf docs: related-work notes, a reader's pass on the fixes
7ee971c58ad6b69c633b920971aaf4cafb11d50f 056dc5a711da60d939e3f555133f743ede18d454 docs: related-work notes, MemOS access control as its §5 states it
35e12def5072d6edd7a8e88dae0e03d6356bdb4d b19a819819f26ab2c50efc1b8427b524a364dcd9 docs: merge spec/related-work-notes: RELATED_WORK_NOTES.md
af48420009bc97a4f1ef6bf12bafa96cef8593bd 2b04d48a4f4c5a1199c2d6ea4dfb6d1b95a561aa docs: size the full grid in FULL_GRID.md (Subtask 20)
5ec265140b082d83be5bf4ecb75938bdbc1eeede 8d3f8ab186b9876c249a48170223a5a32d59aaa4 docs: FULL_GRID sizing, reread fixes
876089121461c6614e7edc28a848820d05b74060 9c2b354db54ad942a7c2ebe81bc9f3bdb7754da9 docs: FULL_GRID sizing, the speed example's tokens
749f47d8d9af4fdc6912f671ce2b77cee1ffbf3d 3d76bf3a098ae5111e2a18703b51880ead85f3ee docs: FULL_GRID sizing, the review's fixes
be347860442e63139b005ccb64a3a48400497e7c df46f9950647e682e5fd2d52dc8eede496c8251f docs: FULL_GRID sizing, reread fixes after the review
451b0d16f80f658d80bf9e1f2f4ac2fa9f8ab273 279d237a03822669d27dbe1dfc8e623830b5ec1c docs: FULL_GRID sizing, the v2 waits from the cells used
ba87ecae836309aa3051dfe58a5330b708e375e2 a25382451a5ca34b83ecb78a5680ebc94fc99b76 docs: FULL_GRID sizing, the R3 rows under the wait bound
6690a60a2d73108017a236770a676987d8b10faa 54248c38ba8c6d8b91faeaa08d05978d23b7a0ee docs: merge spec/full-grid-size: FULL_GRID.md's sizing
3559f5c4dfca3764143d1966557ae83d9a6e39d6 ee8b76b6f64e90bbb9a5981af95e0620202747ec docs: the external benchmark spec, LongMemEval split across writers
53b969f7b064f88a7c31bdc6f1ffde3879036f3d 30e27aef74b99b17454dc737b1eed5bfe5898b4b docs: external benchmark spec, the reader pass
da5f45c30cd4a090e7d0e79be8a0d6dbbe728814 31fefb3fe6f5565a3f9ba498a6f5ff15dedb81df docs: external benchmark spec, review fixes
c9bfde371bcf3c76578a713096014f97bc0efd88 11b88554549e55c69e1c1afd74f5f2b798118811 docs: external benchmark spec, the re-read after the review fixes
92e6a358ee0e347de22e958773d5aa9a12b4efeb 3460b413a36e3f24f79d0051c3769fe0b2023f36 docs: external benchmark spec, writers of every locus and the cycle's numbering
cbeb561cf47b31c7dd02a3d81a1d7dc1ce85c0e9 8b9e6cbe6acb163134956579344567dcdcecd344 docs: external benchmark spec, the second consumer over the judged cells
42592caf4beaf28b3a3aa6ab6e6779e4f960bc64 690e95859d3b7d734a8a423ac1d42d1a4d3d77e5 docs: external benchmark spec, the native-only bound and the spread
8d963b6e63970e04f4a92787717f322a42687505 3e2dae206f9e7eee263c00ff0fbd9712fd8ad403 docs: merge spec/external-benchmark: EXTERNAL_BENCHMARK.md, the external benchmark spec
36a04e09c1d642edecd775ecef76033183655966 c121b580d556e44ec35f06d00263aa655a8b1a68 docs: the second-runtime spec (LangGraph), Subtask 22
1eaccb71c994443c5f9e403dbaba452bb4acd4d3 dee8b41ca47c041bd0eadebd89d71d08e5e3bb88 docs: second-runtime spec, a reader's pass
3de87801a2b885099ce942022f5132a003766f52 55dcb268820e764f785fc2ec8ca8e7bc6d5120c1 docs: second-runtime spec, review fixes
69d333ddbcdbc0bbcab94c1f481d9a833139b4ce c70b2fb1b54aff66a850ea0f5143751e022a759d docs: second-runtime spec, a reread after the review fixes
41ba7b22e65d8346d216f5d4638f334d83687403 9d194d14b93dce38ab6ccc41c45a191640eb939e docs: second-runtime spec, the proposed names
12fe0bd85f1202d7e19d7c34274305d25c518bf2 7d25e76bfb92159f94291a536c8b87d505512415 docs: second-runtime spec, the load check and the pyproject's provenance
794a82a060b88f53116118c695d55d53d97c507c bac058b87fa33d78f38d9e78e0a3e91e8dd9867d docs: merge spec/second-runtime: SECOND_RUNTIME.md, the second-runtime spec (LangGraph)
9a73e19ebc24f09e930c047f09d31171d976d2b3 46dd041dbaf665220f78e2bff7352cbcc42267cf docs: open decision 8 resolved: a no_memory cell per model and the evened-out accuracy; no grid cell before its size and budget
23180d0dd188aa456cc7626bb984f29b19e385a0 1eb1497b8f2aff38bea144337921e7153cfede6e docs(guarantees): triage the audit's 28 gaps into fix, narrow, or by design
4ef81e629ba76664a090a8a8454a991ba2b7ddc7 86d8bb5d8890471620ba64bed666d553e3f33f4e fix(memory): G1: ownerless rows visible to nobody, a write owned by its writer, no empty agent name
632db8ab404e037cdfcf66fa3b9e080eba2d3618 d8f17455ad3dc7b076be195eee96bf20a2924f69 fix(memory): G4, G5: reads by id re-check the user; every Mem0 collection name carries a digest
7e12019d31c4f5b899a274796a151ed89fa7d77d 6051f0b988e237893c321ea82186a61567f4670d fix(memory): G7, G28, G21, G23: the kernel's conversation turn is filed and counted as its chat
a0e932f6ce56d03c5ab54b4b005afddb3886d1fd 8bcf225740166c9061fb7ab9d502293a1bfcd4fa fix(memory): G8, G10: deletes and requests naming no user are stamped against the write barrier
7eb5f2d4961343bc9ac0898955f9b8191f397747 45999fd321272ca6a397e3fe3441ff7cd61209f2 fix(memory): G13, G20: a forget lists again after its tombstone; a write whose follow-up fails stores nothing
421ad1f340b0a8a07d241f8db8d0018692990c2d 3ea4f4c2ed45959e9e8710ebdfa69ef71d93be5b fix(kernel): G26, G27: a syscall is marked done before it is woken; memory requests are never resubmitted; stamp and enqueue under one lock
c99cef81594970ab9b4b492c5261c4d8219be45e dcec4f893b3b6a54645fdf2020aec9da82a196e8 fix(kernel): G9: add_agentic_memory is refused unless memory.agentic_memory is on
18a47ae760f058c7240ea6e7a6d29d56f545137c ba5000431d8b311d645ef6b564278a30ed606d5e fix(kernel): G12: /core/refresh is refused while memory is served; its callers say to restart
e4f3124a2bc80444586436b34bfad1974b561d75 78ff94babaa5f2c3b7e7a5343330aaa4123013e5 fix(memory): G17: the kernel's tombstones persist by default, outside iCloud
bed307aeb3a607a084408aea7c298fe456cb909a 4ac3cbf8f9cc7a60bdbb40542ded0fba0eb79dc9 test(memory): G19: a retired row read by id carries its supersession marks, on every provider
be53029d6c8b46a4415e5f1f9c49fc425689ab86 6ad41f989b1b047e113abf80e8e08296353c66e5 feat(memory): G18: every tombstone lift is logged with its writer, user, slot and event
267d566c38392c9508a29c0d8e7710012fd64ebd 67c0ec846fa8c356b391188a3177b94f3f4c8e8d feat(scripts): no benchmark run starts while an iCloud conflict copy exists under the checkouts
2baac89b8775dfef7806ea57d85576a07b8b95a6 31b2c4e94f4e327dc0c9931d78f965eb8967cfaf feat(scripts): G6: every driver runs its kernel trials in kernel sessions (KERNEL_SESSIONS=off to compare)
8a3e8e24b272d563965dfafdc8cde2372e2b1b5c 98ba976827dafe61920c6182863c34a3b6393fa4 docs(guarantees): what holds after Subtask 20b; overstating documents and two citations corrected
521d156c52e3aa07716fd0ab60b5e9b7981bfd8b 9baf4363acd65b85e543ba650a5a6a40f40dc96a feat(scripts): check_conflict_copies.py --remove deletes copies identical to or older than their originals
c4998a6f68710e0edab0c26eb43c77a5c0c68c2f 5fdbfd51d7f7ec35dd90551a8586faeb5445a7a7 fix(memory): a write whose follow-up fails lifts nothing and keeps no quota slot
1b7e6e6373c229be528fcfe134e455f847dc04d5 33681ab177516664083aa7a994e3e5eb8af627f2 fix(memory): an agent's own scope is its canonical name for reads as for writes
c60ef3b6f67817b001e64982d02065c23bee9362 7e66475f0e311f15209f9b1c06e66aca9628d772 fix(runtime): under identity: claim the chat's turn still counts in its token's bucket
f8588086b5b00ba92de40c9ff3499ba1d3636a86 55d0b38743b73b16f6caccd5b82f6a9d6be0b12f fix(scripts): a file git tracks is never a conflict copy
d110eb1b0d9733f34ac3aeec288babd6ad59c9e1 f61995d431e2ab7674920bbb72d186f021adee76 docs(guarantees): the review's corrections to what holds after Subtask 20b
549ce66fa3170a0373f68125cba9e26f1e86464f 2f43505725d9cc72fa6495270e10fba52bb845d9 fix(memory): a restatement lifts its tombstone last, never undoing another's lift
b580f48a3a6ba9d138db2df6a7464cb7017d7d0d 7e42fc579619444ff45ab8d5f6b3b2ede511a579 fix(memory): an agent's name under either spelling is never taken for a user
333393e0af86a6479412410180f727b1e37b31d1 6cc05415e6079898f055389a38f523bc8418e2f6 fix(scripts): a tracked directory, or a root given another way, is not a copy
a7b1ad7d85f6b55712022d18564a642b5dbc9a54 701bf35c5490e3c4f2cf5e2e8c3480b8e1a4f861 docs(guarantees): the verification pass's corrections
ce571ec0b3e4c2419f1dbd136efa0459c96a34a5 b9a97838cbc7db01d7da0e70d43dd17087c77b23 fix(memory): a restatement lifts first again; a failed write's lift stands, logged
41f74e7b26ba49d699ba4ee86144d83ac87e0757 10d9f82798e50cc1f951533f84648f0b512580d8 fix(scripts): tracked paths are joined to the root as given, in any case
233468379471007dc8cb2b855fa219bc048797b1 7700a90808c1525a51a3d540d23506e9a14b1d0b test(memory): pin that a renamed agent's own writes register no user
55f7faeaf14db1d7e89bc314bc1650b408e51cf5 c1bd7a93efab78a37a52064db5efea4fbeb7fbf8 docs(guarantees): a failed write's lift stands and is logged
056e226338dfa9200e870d9f6f419814cc8316ce 77995465b52de6d591090e8ab5d325e239335b11 test(environment): pin the drivers' pre-flight and sessions lines exactly
5b94e9f1ac7c298a43ad3585b26b646ee6fcb5ba 12130468c7228a860f586175063ec0d2c87e2d10 test(memory): pin a failed write's cleanup and an update's lift log
1b841468c7091fce337074a0e9926de9b180ab55 dfd60462366d13dba8a97111c33070790d2a5235 test(syscall): run the shell callers' 409 branch; pin the shipped config
5ea137486344a6c5a664b48c22795d94c6b0c9ca 7b1a69f6df85b25448b294642d66d929cc5313da test(memory): pin G13's late slot row and the G4 and G23 log lines
f7887c3ecb8bca03b19286bad138a5e5bfd51510 88b57117d8935a656487f3c674aab1890742712a test(memory): pin G8 and G10's own-scope stamps, kernel and library
59eb29b437ed359776da432e060a91e84d444622 679a298cd889726367218c288d512850f41ccd6c test(memory): a row with no stored user_id fails closed under any get
b261156e4c4fbe4cec6e8555e2519bd842e225bc f612ce23697fff1a27c3201d26206ee23c155c2d docs(dev-status): Subtask 20b's verification record; the subtask is done
e3256c8310cd25377fad5d1c49b8b7f9bfd790a0 1f90800845cd1a087326ae5c4661817be663552e chore: package aios so another venv can install it
08ca7453658c5a47d06502974af7fa872b342417 30db8bd09cafb04547f3dd79b0c300bccc868bd6 chore: pin the whole venv in requirements-lock.txt; numpy's pin
68be424cc90bc2248d422ab26e41c01cbbf1d9bb ddeb8115ae3f9b5ed8d8d79698757c58e306a042 fix: every driver names its checkout to the harness
c69ebbe5e00b3a19808cfb3a195a60d9403cf798 93ceee6de262db384eb3705bd36f027832d488bb docs: the checkouts left iCloud; the scorer imports the matcher
9ca0a7230ec62409d360c88df7a342d08d69907c ab93e13a7bd3db0263848e129f8177808ccf905d fix: the checkout is no uv project; the install needs no index
4c8c50458eeffb822100915b1e8afd4de6ddebf8 c2fde99c0d3ef793f922278f222b4f0475a527a8 test: pin where each driver exports its checkout, and say what it ties
c97a3b6f81e0da5aa4cb062718691bbc9ba00577 580e453e585986c4ce748631e8278047104602eb docs: Subtask 20d part A record, corrected by its review
c8efdab67e9933d10517ca4c2567bec838a9512d 7822bea0985b73d7244e5eb87905d8f923460959 test: a driver sets AIOS once, in any form, from the 20d verification
d9d3a48d3f96e6127356a74ef8d13c3978207329 6c829495c0e5716af4732ed942273c447dbaa530 docs: Subtask 20d part A record complete
762ce06346c830fe7b5cddeb4299e4d8534abba8 7f0cd3edb6b8083757d61db03ca2426d5ed001f6 feat: scripts/backup_records.sh, a dated key-scanned backup of the records
6dec242ab2355edaf415278746fab1c3aa02b061 d3960db06404a6a2a26734bda1ef46747ba4a6f1 test: AIOS's known failures collect and skip with their reason
0e3974b5e96c76a084c2f98a679141a0ef3e93f8 ca59c84fa6df1e18673d82571d351be8b92f0df5 test: the suite on Linux and on a loaded machine
7ae23bdfacb13bbf09cd215302c5e84b4420e332 56c366c69d787a14f2ec853909d2d500d41d1296 ci: integration tests on all four memory backends, no API keys
ac41cf576227dc145b77cf0541c51704f8515094 1c18d89be525403ad6b46d00e7da9c455a5a97a1 ci: Tier 2, the end-to-end trials on qwen2.5:1.5b in Ollama
0278eab2bfb4ba1159d73bfe24ae71f87a2c9dd3 f6c1d4ee1e63f30884148379b06b39b00f518eb7 ci: upstream's live-service workflows also run by hand
d54bda3d8b53033c33d571987a54010ab5b05460 4166ff9989c9f75d2470a271e00f3b0f33feb062 feat: backup_records.sh also archives the human rating runs
f0ed19e2468b60d96cf3993a5eea183f2f5dacea 27b94cd1194babbd73f3b44be7fc204213b01e89 ci: Tier 2 serves Ollama itself
19cb70c5f1f11a4ba2fc39da116f869d530888e7 e275902255bf389b472c2ccbbcf2d7766922d52b test(ci): the guard, the backend selection and the e2e checks, from the review
3e62c38f1ecc8b4343234b1cc3901ea64fe41ba9 e54519d8f7acc474514b2eb7779ec0b0fa33d77a ci: the key scan reads every commit, in a workflow of its own
47a5a43383feead6487032e9e82bfe96a72836f2 38c06ce17b35ef3b2997d48847318a0a7037448e ci: workflows and scripts, from the review
85c4b6b0b7aed7d6205f815363bff6ed60f9169f cfaa858e0dd4999e327438e224b55feaf60cf54e test: the known failures, from the review
92e23a675e6dd57766caa4d07e4c5621f54a6267 b6253b8d6c916bc22912c257b4a3a4018b2044ee test(ci), ci: fixes from the verification pass
6afd1653719da75b16958a8edbde437a35ade2e8 df80bb251dd3b56cc3238d5566b2d176c0568c17 test(ci): pin what the mutation run of the CI scripts left unpinned
efa3802107027f1e2b045c869bdd6712be6063d7 28f495fe1c235c0663d43d2e0233f8de1a9649ce test(ci): pin the guard's per-test failure and --backend's selection
048be2ebb6db21d01ade0539d636fa320e30d55b 80d0bc1eaafb91ad2a5fd0ad3ccf06095ab2ce0e docs: Subtask 20d part B's CI guide and record
62576a6d84765e4551c86ba74f7a3a5bf365b8e7 ed7397fb3a66fc2520b06784988b9a9c44fdb4d1 ci: pin Cerebrum at b2c6878; record its green run
d1a77559d3e2851133016603b9b8cc36f4251675 0f897fe91d8ac0aa849e8e4a66524b5ac732cfa9 docs(second-runtime): decisions and the pre-registered pass rule
0292af572e0da00b818f19ae6e6b43bf6cc043c3 7fa62b2046bd69f53309c4eac70179f076e060a7 docs(second-runtime): the review's rulings on the cells, the extension, the reference, the boundary and the judge
52665c45c636376fcc4db67c9fb7179bc85f5750 98a96d454efd1ee3024ba0d0633659a050fc10ca feat(scripts): the pilot driver runs in-house cells, without the judge, at a frozen tag
955607b81b1e4fa92b20c9894005d7bf42157bd9 2b745b06a290c85f37e3aff35128fc7878dca28b refactor(memory): the kernel's acceptance rules move into the library's MemoryHost
fa532aacae542f67d971e8480a5a852a02d4b305 927fb73e940e452e16b3e60cc3f5c27b1d5ff1eb test(ci): the stub answers a v1 writer's schema from its input
c9b7bf672d5ad569276a2fa0b7c4c892763240b1 96b1868e47fbdeb26eb5e378c103d1fcc870fd60 feat(scripts): the LangGraph cells' settings, from the kernel's memory block
57eaada98baf009715b988616b2d64298f1e39cd d801fb34b861bced875d5eeeeccf8b16e5c2d986 feat(ci): a langgraph backend job: the three LangGraph cells on the stub, no kernel
7f45abb277ef94a1cc2d46de27eba03eb469d4a9 fc3e999b1327ab2c997352cceb83274e2c536cf0 feat(scripts): the second runtime's driver: functional check, cells, AIOS reference cells
7cee1022e1e5042dbde9a0f31cae0894feba6104 0c5137f1d8a5482496b5abe5b268fbda26d4874d fix(scripts): a cell run again gets a fresh store and users
cebd620814a80053821e7f081b618dcc271c39cd 02c85c53fc41114f421425f8d833e143ae86a146 test(memory): the kernel's request path calls the host's rules
99516f370cfa97694f57ba44e9392788f0e8fa08 8a8d0a361c11c10552e4923051e1fbc1701e225c test(scripts): an AIOS reference cell run again gets a new prefix
447d76a605e905412851225689d58f98111c07d7 47e0196900afdf1072081f5d39027ca7bae8983d test: pin the mutation run's survivors in the host, the driver, the settings and the stub
72f0702f30c8b96332a763c8bbe8cbf8707a0e8d 579afdef5754dc2cbc1d470e38b1efa7c6047c7b docs(second-runtime): steps 2 and 3: the move and its proof, the layer, the reviews and the mutation run
9c25a6aeb72b92c83ebcb09d3ce773b27daeb849 7c778469353fe27e8856d260ddcf71f233675499 fix(scripts): the second runtime's driver follows the drivers' conventions
84c0ad1d09bd2324b765238286f1914c21705e9f ab6c4d9dd3c7d550ac7f50f66f128d37318b3ae4 ci: pin Cerebrum at 44c0cca
fad977791cf648409574fe52133b7962f8cf737f db1c2d8c44938b597d324e5130f3c5036bf7740f ci: pin Cerebrum at 0cc0022
877133a530280e17b05a17e10ccb04d4ca09846d 1c6c3fc5514311a5a077d3e404ee899e09cd777e fix(second-runtime): the AIOS sub-driver does not archive into the run's ARCHIVE
de7e9aad045af8306bf76ed44637c0bccc827fa8 2bc6ce8e1f69fc1f8594c32f2fdf1a63c9aa6127 docs(second-runtime): the result: REPRODUCED, with the judged scores beside it
83fad1f3072a6421ec66284c286f1b3098d6e1a1 6a5116acf6b53a2c0dad8ff6e7cae32e79307670 docs(external-benchmark): decisions and the pre-registered rule
b7456e8c4cbb9301228dff7d6aa006b5c7e8ad09 27e7a65a993ebb66034e4cad116961c8206cf3e0 docs(external-benchmark): step 2's rulings: 210 questions, the calibration, the extension, the manifest
2492ae05f81d79b429ad6631a862e73a1e49bb12 d7c0936ec5525e806ff15ddaf39044e2bf9ca3e1 feat(llm): the reply names the model that served it; max_tokens on the llms entry
2b277efe283253f15d5ce6e6b986efe811b2afe1 cbbd7c3edb36835df7a7a62b4b8fb799224ebda4 feat(scripts): the LongMemEval driver; set_memory_mode --inhouse-path (Subtask 21)
6f82e63bb855fb92d3f30d60cf42d264ef2d5dae 91be589720c9b1d65fbdbf83822a5ba7b01b5470 docs(external-benchmark): the schedule's values before the calibration; s corrects step 1's power
8555e648f2815bbf507f434763c78c7b29eb61cc 781fe63fe1fdf7e2b1c9b833b4ac48e7c8137c90 chore(rules): ask the user before any Azure or other paid API spend
a8cb65903d0e4f67d5291f03345754566b6fc7eb 85bce838591077ec8658e867c9ada4723fbd96a2 docs(external-benchmark): the calibration: GO ON, g 0.425, f 0.975, power 0.56 at 210
6eecb122e415b7780bab1288987aa86e0f22bb46 e0e4b1d059c2d1800982d12539e8539ff3b9c6ad feat(scripts): the LongMemEval driver's FC12 mode, gated
2e8dbc32666e9f1cbeb1bd75b2fbbce978d5c12a 4f627122ac8ddf3888e9a5791f59a4629a5f0ec4 feat(scripts): the LongMemEval driver collects a submitted Claude batch (CLAUDE_BATCH)
b7b0631c5844c5494ae70bfe7d6379f251bf99cd eb52089a565e7910dfb92d898466ee6c1df111e3 docs(external-benchmark): the functional check passed; step 2's record
b603f6eccfa76311ae159b331ad9e0d01e45cc33 8022bf4ba71c050adfacb588be9c7ef8be13760e docs(external-benchmark): the empty user turns; the tag moved to the fix
e7519710ffe8e7db7c0d117516c8c491e863c6f7 62162d8620b9449df97f7054cbec5d326b4945b2 docs(external-benchmark): the 210 result, MIXED; R3 being run
8c163d8a9e4a268d897da17e3a7038bed430c478 cfe8326bcc5916db242a5860a0075b5d8101ad92 feat(scripts): the LongMemEval extension's judge window and the rule at 240
c4225d32ef101ba7ea16f488945e7e6dd6785e72 d483c09db302365397dafe4ba48063353c87f342 fix(scripts): the rule at 240 only for the judges the window ran
42a9e246c19e9ea6a5780c7d1972f6e67b305bd9 531e1e5c464c4e115bb405616ae236022f603cbb fix(scripts): no outcome at 240 read without the primary judge's run
5a3069b3ac23868b58646508bc8e581abc6e8b4b cafd59eb97cfda7a006ae5c0139a17faade34968 docs(external-benchmark): the extension's cells, the sleep, the ruling before any label
7e1f4668139ba47db1acb19d7ae03926d80f8757 ea0d9ff9995cb2320d4258999e8126040eb87f7d docs(external-benchmark): the user's decisions and the sensitivity analysis, before any label
aa3ab3f6dad125dc2153f0fbd6126597909343a2 1da447109000fde7c9cc28abd58e62f61931e6de docs(external-benchmark): the lid-close times, the reloads' trials, the faults and the differing pairs
91cd84a76d4220ab136252d6bc7dad731039b05a 16b9efaf483ef9c7f9c4e59dbc3cfa75a459d8dc docs(external-benchmark): the 240 result, SUPPORTED at the second look
b13c49df80e7209f86bfe4b7dd41501f129d9a96 41bc5f35c3f921605b5eea3fbbc85b6e900cc6bd docs(paper-notes): the LongMemEval findings (Subtask 21)
2a72144787a1925442b06202a0652ac52d27ed74 340cb625944c48fcd01301589bd23680b4fadb39 docs(external-benchmark): rule 6's review of Subtask 21, the corrections
922c7d616ab61a48e11e05a3a23b339576ba2e04 1fb78b279e41e60f2473d086f19d568cb6ee2e4b docs(external-benchmark): the verify pass's corrections to the review record
888dfced0c95b9294d78bd1ba00b19d538b0d20e c01fb624e18f69a200672bdf1d18d3c2976a1772 docs(external-benchmark): the third pass's wording fixes
159ad7bc9727f642a4be334dbac5d912f03b89ee 5ba41f1fad57742d521129862bdfc3bcf1e12550 test(lme): the driver's approval gate and its rule at 240's labels
a75b497c10a552419ace1936bef0688e263838fd 25288307a95849042ad9a2a973ef345dcd225a35 docs(dev-status): Subtask 21's mutation run, its suites, known issue 67
1a648976525a317160ffca45d56f6229c08d6122 d899b041a449faafc7b88f00013ac51be8f81c69 docs: Subtask 21 done; the mutation record corrected by its fact-check
e0e638b1856e06f46da34b29377086ccbb9bbade 58ad77ec64a1e908edb7c64101574e8927c20698 docs(full-grid): Subtask 20c step 1, the grid's redesign proposed
64e057787a06e311d5d81533941e0f83471bce02 e1805b7e3f2e6b6e536f9c1080ea057896f50da0 docs(full-grid): option (c) decided; step 2's windows and their order
4af1a2e2a468ef483ce5377bb25b86b961c1473d d1e8712cae7535f37094692cd67b6f6ce826c49f feat(scripts): the extractor test's driver, dry run and config switch
a5dd8391d7c6159f28541bc4321bc50dec946b47 aa0ba82e0909c246fb2db03a0a0f255e68b3e74f fix(scripts): the review of the extractor test's driver
bbd2692e7f0225bbd17665ca96440c6fb98ab719 556f9b5f03200c16171f7ecbf3d5604e59a3a41f fix(scripts): the verify pass on the extractor test's driver
af5133048d83d26a852fc74c01c4b607de7ce7a0 eb5e6d93018dd184403b9425c8c5b852970fd956 fix(scripts): the third pass on the extractor test's driver
294e122b656b03eb34a83ac6ab94229375c7bb74 568a5be99ea246a5b7f5d55aedfe6398848368af docs(dev-status): step 2's tooling, its suites and dry run
c714281bc33d3dc853d7c75aacc1f9faba886eae 578eaa9f845b2dc4afe06ece45084b3c45018d53 docs(full-grid): step 2 parked; the grid extracts with gpt-4o
8860ced37b06988bde2759c88edcbf788b37c9c8 be148cfe083560c01571afe70873741c528ee194 docs(full-grid): Subtask 23a's build order
1b89893af9af975ec4ca44868d93d9320fb566ad d87fd4b25b091bd869b12989212f81953f3ae1f8 feat(scripts): the full grid's driver, host checks and dry run
297770419a6e694711e2bf031e67d8ec2ba1263c 02f84663e2c94e3e068851da5b85cd14a206919d feat(scripts): the grid's driver refuses a stale SDK copy
258be536c41cb453d1ec87e47f7ba031ed853e57 6c818d4da8864fcf92a72f6d0ad1fb2347663a35 docs: what Subtask 23a built, and what the pre-registration must decide
e7ddb6ad841cedee3d24ebe1471bdc26233f2d02 6164ac4804f384874cb6672aad931e1af7cdfb04 fix(scripts): the review of the grid's driver
bbae1cea8ec18027a4275f8fe3f3db9b0a4bd6e1 84605091432ed2eeced69e48fffbf1b53695fbc0 fix(llm): a first batch of an unlisted Ollama model is served whole
eecd153fa43e1848ad1417b6eb7926a09a7a7ba1 470e3aaf0bbacd5307e876f9038e990ec4d7780e fix(scripts): the verify pass on the grid's driver
861618afac0b64b6f7df60a670209d2e6661bf54 77592eaa397a9c20b20a5ab879475500fb38138c fix(scripts): a grid cell records the driver its launch began with
353f07e4dc75a6e3e66bc2541968c0ca8ffd10d6 0f6d7c52556e8f7162f05936d36d2864031fbdae test(grid): track the recorded Ollama logs the driver's tests read
e529cadd60bfc09834a64c67da4ece20acf40902 0cb22653efbfadf2d3d52aef6238f34c004790ac docs(full-grid): what must change for the grid to run on iLab
05fe76fed4bfab92e546765a748f7980aedaf39b e06f418fadf1aa75bc3a1408d5087f53cddeb5a8 feat(grid): a cell is one self-contained job, local or through Slurm
1f5bf679385e86bbe1d96991a4b4bb9613241e80 b8fae4d5f1b28cf16e8367b715f861800b788c28 test(grid): the dry run also runs cells side by side, as Slurm would
60d5431c146340632cfeaf3f862a033a22ba1f87 4edb1947c25122c61f296737383156cc278924ab feat(grid): the probe alone also starts a database
56bdc486ad07cc883ea4331fa17a0e8f32046859 3485237d7d637265475f398219652b8d1e54a7b3 docs(full-grid): how the grid runs on the laptop and on iLab
7935aa93e4e34e64050e5e5a5df529569dca6655 0e604f0e2bf7ca1b9aad3c9a57c7c6f4ba3364af fix(grid): the review of the job split
a795d80cb4d565ed58c4a766a3d762010ed9845f e9f262f5d719c3a941d8e64077bb4e21e5aa00a9 docs(dev-status): Subtask 23a's record so far
6a8a882b4d20f00202170fa2436c5dbf266a646f 1a4ced847b732d6ca1efcb67c1de2de97f321409 fix(grid): the verify pass on the job split
9b02d20300053525aae3f9dc299c0e6889cb01fe 32ff47ef8b722606b71629e9c9f8bcb20fcb93fc fix(grid): a folder left half made blocks no launch
799124b8f2b0045de3f6b84685fd769024b6093a ba2c7886003fae031ffc5b1b2b526602e614e0a6 test(grid): pin what the mutation run left open
515127aec3ecfcda76d4b6ffde41eb0ed51f585f e2eb3cdcbda13c7709f10f5a5c161bd7854af8b5 test(grid): a cell's log is read from its mark
599d305224590cc41c3d6900a6596364a4796a01 b9155bb0c20ec6a64f6b17c1f6f1f9519b62b4e6 docs(dev-status): Subtask 23a's record; known issue 68
b99997aadf55caed000278e8c932a2a1ca0846c8 3aa21b8792c16ba15cefd3791a484b7647389710 feat(grid): the whole grid as one Slurm allocation
2b6f325abfc5df0ead317083576903c7478db85d 90c40700fa3669b1748fb11b7826dd6d14cd473e fix(grid): the review of the single-allocation mode
08b295920c167cbcc2c154fb2fb92942a4783d60 ef29b4f4686e8aaeb0505706eb1c32bcd3e964ab docs(full-grid): the single-allocation mode as the review left it
110b0514f17d9c222d6a182322eed50aac5696bd 2a722ba4a106073af6c493d694db197ee877ba76 docs(full-grid): reflow two paragraphs
549ab665a4cc6b5f7ec9a0055f6d4ba0a7f164a6 deb5fc68cea75a7f2d162121946ea43176b6ee61 fix(grid): the verify pass on the single-allocation mode
8eb9c057e5f52eec68171c6dc7c4e013336309bc 7a2076a4536dbc5609b85b3cc2258838c8c6e0a5 fix(grid): a time_factor under one is refused
7d18ed0e61bc7f43cb4e172047d2b27d6774cc79 5e78401a93f413017c07ee0e48de68599bf604ee test(grid): pin what the mutation run left open in the allocation mode
67c42eccc83c6f3097c9bcd95c30febf3106e79a d405b8ea42e7c61aea1de4a8348984c3b297b2e4 test(grid): a failed cell's end is in the timeline
890f5489e60837054a556afeeb1d242c382be8b7 0e7b71fbfdf99ffc22e63e7ca8cb731c8aebd89b fix(grid): the dry run's allocation cells are cells of the grid
7d8d67efd9705c5de3075eb7ccbe9142949c1558 6f40d618450eba86c9372268a1a24ff111481cfe test(grid): the dry run masks the minute stamped on a block's lines
e24a9defc5ee1d03bb9b0c853be149e0a7cab0c8 2969c27f9a7efd3a1401f95152c203ffa733704e docs(dev-status): Subtask 23b's record
```

## AIOS: 29 tags

```text
6cc55ed47f72a3e1c711ab019e561fe6050627c7 309be108478e2f137dd9a3e523c83d6e07a49cac neurips-subtask-01
3ca3b271743f69835a45cb849a744e79bf625710 7c648d1ba47ef10cad330bcb39de3e9ae6969a18 neurips-subtask-02
cb6df45d86a4e1825dda7a6aff1aa118cf2bc926 7fb6353cd913efbc3c81b56e50f1bf13aab85abd neurips-subtask-03
1667c2f6e0920847a146e2699ec6a7383bfbe729 ce1e136e7bebbacdfd276069e1a4bfa3fee242fd neurips-subtask-04
c953fad21b0666ac4fa5f59023c28eb7bb51c7b7 eb779bb75f1e1ae1187b4e2da5fced2b4764a45b neurips-subtask-04b
765f91cdf772f61b1924a6e8248389f08318c1c3 8cc8a4de989808423c6d665a1ec00aca83e7438d neurips-subtask-05
4d89763fb0341a793d2587e6afac493c017b336b 4078d567696a10c313e4231367b58468ece7fbcc neurips-subtask-06
7338fb343eed772400083232d1c33f8693950069 8faf97e3bb3c9bcca78818f45f2c5b21922fa9dc neurips-subtask-07
5eed327200621ea1acd2d6182bc748abcd573383 9007950261b85f2b376813fd7489481a0bf5af88 neurips-subtask-08
bcd45bef047ac68bff75503a6ac4405cb7929f5d 15934b386dd054c98d75c562f7164445577186fb neurips-subtask-09
400cfe2f5ecdd73eb748a26a3e8d3ceb3655a665 b97ebf73a070da4363bdca8197c63dbe94cee6ea neurips-subtask-09d
6d6d6a424db00a498c5a857add1d5fe9391ba955 53ab50cd2273adf0d35a59cfc16bd55edd3cc899 neurips-subtask-10
09067f4af75299b8ca88ef8165155cd3ebe5df2a 0ab4caf8d3f8bffb98f245d0870724bf50a68127 neurips-subtask-11
e4f06694a2263c048f5db433fcdf790ad8f25141 005cc822c715bbdb39a88babe9bc3d05e3814c45 neurips-subtask-14
93d188c208e3d1f197e03159333eac3faebe942a 0f73a16b58d14a62cf7d895d1c7f66a3f28e439d neurips-subtask-15
483a80ffc48dacee70c90b17afeb852e305ef93f 151de127d0d2e49c3e8258a3af0ac8c7a81e9b0b neurips-subtask-16
0b463a41cc479bfd1b3036496a3fd44a06d9ed50 d1f892aaa176ae2229214f036ef73c4cb6d894a5 neurips-subtask-17
5d78c12c1886d3b6ef0245d1af75de46a25d5f67 7b165c334ae377855cfa50810db0c4f2552a5138 neurips-subtask-18
58395db8979e925e518c558ccf24cc20aa942f9e d7a4fe4b68aa60166cf08896049ff3f07aa50c3f neurips-subtask-19
980cbc5fac1170c1ba3cff49734fb824022100ca b26ec79a1312317cf4fce101d7d1e0948ea50117 neurips-subtask-20
b261156e4c4fbe4cec6e8555e2519bd842e225bc f612ce23697fff1a27c3201d26206ee23c155c2d neurips-subtask-20b
c714281bc33d3dc853d7c75aacc1f9faba886eae 578eaa9f845b2dc4afe06ece45084b3c45018d53 neurips-subtask-20c
1a648976525a317160ffca45d56f6229c08d6122 d899b041a449faafc7b88f00013ac51be8f81c69 neurips-subtask-21
b603f6eccfa76311ae159b331ad9e0d01e45cc33 8022bf4ba71c050adfacb588be9c7ef8be13760e neurips-subtask-21-code
de7e9aad045af8306bf76ed44637c0bccc827fa8 2bc6ce8e1f69fc1f8594c32f2fdf1a63c9aa6127 neurips-subtask-22
fad977791cf648409574fe52133b7962f8cf737f db1c2d8c44938b597d324e5130f3c5036bf7740f neurips-subtask-22-code
599d305224590cc41c3d6900a6596364a4796a01 b9155bb0c20ec6a64f6b17c1f6f1f9519b62b4e6 neurips-subtask-23a
e24a9defc5ee1d03bb9b0c853be149e0a7cab0c8 2969c27f9a7efd3a1401f95152c203ffa733704e neurips-subtask-23b
ef05d66561a880727598da0f7b46e5894f2c9045 5b5a4bed2ccc9ba7e15048767629ed796c96137c pilot-v1-code
```

## Cerebrum: 194 commits

```text
9b18ed73f8efd883b54cba077f9e985575890bdc 0e9437afdbfe9195f95fa09a8e6914b475cf3bef feat(memory): single kernel retrieval path for injection and SDK search
f9e91630bc8ab5179ba1432aebfdbaf45cc3c5f7 8f6c685ab485aac7b839dd7befa37602fb36bd95 fix(memory): route conversation writes through the kernel; owner-only update and delete
956d54f4ad26acb4d8dea19942414cb264bb375f 0eec9bdbcdf2ee3f7b15df08c42ace0cc8eec29c feat(benchmark): record commits and config in results; add re-validation analysis
a323c1a5b704eea1278ea2b82b94e6a085e7161c 742294f26267cfcf3495207d11464fa24aba3904 chore(benchmark): freeze re-validation provenance
99933e4f3b5504552ce975c92cecbd153942e028 4de77a3413e56e5ca44414ab95303533c4c1c2e9 chore(benchmark): record tag commits in provenance, not tag objects
76dc9f1fac3c93220c1ea906e33e112aad9a28b6 540ade313930f4d17a3721daa9095248dabcac0e fix(benchmark): parse fenced JSON replies; fail analysis on failed trials
63de8534f5c9f6ce92797f23135b984edc9aa315 886c5197e7520a761a29d5683b749d613348361e chore(benchmark): re-validate kernel_shared and mem0_default on neurips-subtask-02
7734234d04f6661e866bf03854bc4be642e54047 74cae95d9eb50bea027c2fc07893dc06b507f245 refactor(benchmark): rename mem0_default to kernel_private; condition-neutral judge prompt v2
c3dc42ed3e01656ec3beeaacf0453eae6c9eb9b4 60f5ee45898b9a406ca34f4953473ac9246552aa feat(memory): provider contract with scored search; Chroma in-house provider; update stamping
2d2c8f076b9db3a2626547ef1a388708643de5e8 13b16f3cf43f5187676d0d39c48b65344cebe612 chore(benchmark): 30-trial provider smoke on Mem0 and in-house for neurips-subtask-05
549d81e3f419fc4df74f4bc8435a5a356bdbff0c 5b864cf27bad29920065822558a9c3cf17accb60 chore(benchmark): Mem0 extraction check evidence for the native conditions
066bc29d4c3ca46143d16290994d51cf21036e08 db034a31032c90f7991b60cdb1ce6be772eb7412 feat(benchmark): native agent-managed conditions for Mem0 and in-house backends
52330ff688f51e9ffbb5ebf986dc10dc9e9164c8 ffb0f027e7670018dc3f923befc34a42f6927446 chore(benchmark): 30-trial native smokes for neurips-subtask-06
f0e18ca0554d338fe32f2a4232cd9f956ad61ca9 2985b1a8057060ade7fa13b80301873cdaf4cd5a feat(benchmark): per-trial token, backend-LLM, and latency-breakdown instrumentation
16da0cb5f4a446116e12c454629100621be24a9a b36d6f7fcaa9b2294cc5b20e5a6eb4cc259fb15d chore(benchmark): 10-trial cost check for neurips-subtask-07
408ceeae226a84052b8f27fdee4a97af541a0b75 5e3cc3d29aedda1d4560f819e7ce836f0113c215 feat(memory): extract memory pipeline library; replicated-logic locus condition
d6dd2d94de8a69048a8e36bee7744f1881540c07 9a6b4ac92b42ba99effbf7d58cc1ab4c4b8aa195 chore(benchmark): 30-trial locus smoke for neurips-subtask-08
f9cf426ec7f7cabe71651aefa8b243bae89cf84f 91747ed2c43bbec038060c800cc7d5de55d2092d fix(benchmark): judge retries, then fails the trial; no keyword-only fallback
5cf8b8826a50c310e948ffb6e17826aa44573434 70d928b5c84f39b024bb429c862d36ed543ec18c feat(benchmark): fixed paired dataset; stored-content parity across loci; writer validation
14b3c67279150276e07ab403bc23e79a03bf1105 91806f44cf38e7d9c64c259956f6f8b91547d796 feat(memory): shared compact memory block; fixed decoding; mem0ai pinned
be72d70052d921677f6176804f91970b30f8857d 7c6feb5e40feaf9d7612ba76ecacb100b7832b0d feat(benchmark): writer retries sample; greedy judge with recorded decoding
720a775a6b23db0eaa8d825ea5afbee48e08ac9c f4f34d389a4aead2e4f3f830656414db8c1263b3 chore(benchmark): pilot_v1 9d re-baseline and greedy re-judge
8ed13d5ed9020320ab3bf8705ef2120b3cbbb0e3 49efa596c855c7e67b4e6bf9465f6812bea9b586 test: live-kernel guard for the Cerebrum suite
2ca7fc7dd937561c973beca6f3dfec0b30d20f0f 1eaa5207ddbdcdb79850ede5481883527f9707d4 feat(memory): Mem0 extraction at fixed decoding
3b00dba77d2dfd7c6234110fb434a19098a27c77 1f34fc4dc48c3085571c1cea6f8dc7c2f15cca31 chore: pin chromadb 1.5.9 in both repos
268e270f289f090176d1a7f0ac4151e6b92d5df2 d6800dc00f2486912aa2fa4434c617f5d4dcb973 feat(benchmark): heterogeneity dimension with grounded agent variants and judge-free leak/miss measures
3c6b11d9444b87f8584c129745fa5b237780e40b d48c4f610a91f95c69924c1238319605eb55b9a3 fix(benchmark): heterogeneity report checks V4 settings and V5 per cell
04631f66f2091f261b2355c5d17f2a2b4e191b6b f81359a85fb11da1df89afa8291ccbaed848a84b fix(benchmark): fail trials whose memory backend failed silently
14b1c133a8c5d7ccdd7bcd2ffb968e2ff7f242eb d254b262aeb77a80c821c6d5149020940c357e83 docs: Subtask 10 heterogeneity functional check results
7fc576923beb5800d200968cbe62a91eee62f67e dc39a762d84afe061a5dd089999851ecba90afba exp(pilot): balanced pilot_v1 heterogeneity schedule and --schedule
d42212dd15217f0278f4831ffedaeae30e656988 b686a731837121db7b8693447e0ff34f09145745 exp(pilot): pre-registered locus × heterogeneity pilot on pilot_v1
d5dc63746878151bf7f4dce3349ece6a514973ee d4729a789d2f861b2ec2ebd4b2f12c4ed84913a3 feat(benchmark): split memories_missing into withheld and lost
b5c43fe54f02bc0477bd8a6261a4d6a7b7346e35 49c3ffe2b607fbe52660ab0ce7e3e999a7ee2255 feat(benchmark): accumulating multi-session benchmark v2 with recall, recency, contradiction, deletion and privacy probes
7d759ec1e179df8fdeae72e741073250aec009a1 6b061c682d229b5a2925659caa84ad0f5d343f00 fix(benchmark): V5 writes a v2 base event's fields, not a fact-less stub
d23dc6aec84181f4301c6904d72dc08d13d74b6e b72c184fd906168fad9289dbc5019d8cdb270aaa feat(benchmark): benchmark v2 analysis (pass matrix, criteria, contrasts)
65cdc52f92c7d23192cca61563c8392f1d90034d 058304fd917d4b10d40344630c2fa1643abcfb58 fix(benchmark): v2 cap criterion per locus and backend; matrix counts contamination
4fd6bd0858c762edc83668f08b31c75950025d18 00c0aa205e0ff7d17a6132fad32578c9a94dc601 fix(benchmark): benchmark v2 amendment 2, meaning checks on paraphrases, scorer and harness records
1eb5ede41a9e33bca228b013d7e9dc2af60e853c 12f8fdbd1c01c91bc72898470d4a00a57661ea90 fix(benchmark): users_v2 revision 2, contradictions that conflict, paraphrases that keep their meaning
99466122ea8109cf3d74fb6471293ed2009d964d 888573b03212b2e9aee0bcfcbaf3b968598eaee2 fix(benchmark): v2 visible_stored_rows follows the native consumer's partition and visibility
2bb46b824a5e3dd7278646ffcf8735284a9fa2de 4cf084b6c8babbb6864aabefb2d8c02c80500059 docs(benchmark): v2 functional check on revision 2 (f14c), analysis and provenance
8dbea1e043e270bf2fbf3fa672ef41d825c839ad 52733b02f8313766ca8f86f691bd142fba1074af feat(benchmark): v2 analysis readings: exposure, carriers, what the store kept, failures, slots, earlier answers, integration block
c7db8e4c12e183f5f779e0f971186b0a4b035049 fbd7c4b13e6e04c19315fc2b3b5d10fda75a4ed6 docs(benchmark): v2 smoke on revision 2 (s14b), analysis and provenance
7d4224abd33d740e762d5544c14d3d771411ae42 cb36efb910334d106fc9f78dffa8e929b89d265b test(native): pin the consumer's Mem0 order; replay the smoke's ranking
4ac61fe72d3f4579fce153fcc2048bd95707722b 5a36c71ab5e7fbe084b3c4d13877882d8f8ca3b8 feat(benchmark): amendment 3, probes write nothing, budget 300, revision 3
5b5f0deaf0c46e7f70e49284d7fb9ca2a51bb221 ce4fd87711ec521354114753355d616ef2deffc7 fix(benchmark): meaning rules for the contradiction statements
af078c3f12d8d14a9334cf9cca8fbac3223abd72 97af70107aa9110fa95531a7df063261394ee3f5 data(benchmark): users_v2 revision 3 (Amendment 3)
596451c56d068ab7d07aa4201ba49ab0c4dab6d1 fae0b374b7d5314d4dd2339e38a326f8e92a1884 docs(benchmark): v2 functional check under amendment 3 (f15a)
059e5a54433c0043e5cd09bf5828252cc9e90bbf 19a9499dbeb3918b28346334553a79128131fb8a feat(benchmark): amendment 4, the user's forget, supersession, the raw audit
5b3295ea108fa3e7c2e772d0ad83e45fe2ce935b a566ab6b4584af143941a4d203d25e8df3b72c5e docs(benchmark): v2 functional check under amendment 4 (f15b)
64da5f765ec9cd9926dc486f9b167f6b0574a107 5158b3e1760f97bfffda611d9e466cc243c8b65e fix(benchmark): a write its own session's forget emptied is no extraction failure
099599463a94f352016fb3d508a087e73512c842 c0f66ba36c17e13756bcdede6ae782bb159351f0 feat(benchmark): file a miss whose target a forget deleted; count folds
8245e5fc337bcf86a5ff31187302029189a85bf2 e8222aafb3c2c1e62ccce5e08f4d2122ef029d8a docs(benchmark): v2 smoke under amendment 4 (s15b)
ec623ab14a46494e9ed4ff0c9e7451ab0319360a 9f838d2b681c61615276a0d399d3fde2b1d4d24c fix(benchmark): the review's harness, writer and analysis fixes (Subtask 15)
80a3c7a8d63beead3a15fb2d2d9dd6c69f34971e c7dbc1ccbca1eda64d950ab0e9fa9750f3fe8924 docs(benchmark): the review's corrections to the Subtask 15 provenance
ca91a1301f8091c5ff354efb8e6ac746ccb3d6c3 d4601d53b4639699d87fa9dcdcfa5b1e30d8fbec fix(benchmark): the verification pass's text fixes (Subtask 15)
05e5cb71ed696e23d1a4602a300ea955776b6f15 eae5e2faa55a405da3b64397480513477629a10d docs(benchmark): the smoke's dates sentence, per the verification pass
e1e1ff7fc341ae7a2ad007b09e921a034476280e 65f234f9e628e5ab00ac30990acfc75d2801b39a docs(benchmark): the smoke's December rows, among the rows that remain
c2f1ed3e1f4944797d9a45cc153133e2967c0d8e 1ce89896cb6bed0d7b20b3af48ef7306555d4302 test(benchmark): pin the rules behind reported numbers (Subtask 15)
46b884224e8c2fb08bcca65af56fc89f2c21030d 325e6f886d2f284290b4f90657edc1ca15c102c2 feat(memory): Graphiti temporal-graph backend with native and kernel conditions
2cccb44ad3fe51bcc88380ca8c778d216c2f1097 39b96c8797c797b4abe01c21924eb3dbdd6aebd9 fix(memory): Graphiti writes JSON as the user's message (Subtask 16)
674014320e13c2a1432c6f057dcb1c0c9d06c6bb 7f3bcb42ee1310f243770fa30794fa774fa35cc4 feat(benchmark): a Graphiti write with no fact is a lost memory (Subtask 16)
92fb30c2009a6cda5dad983874e63c04baba0a98 1388cb26291d1303dcdfbed4728c56928aee0c76 fix: native Graphiti lists a writer's rows by agent_id (Subtask 16)
f34653bbef61ce901214428daffc6efc79cba3b2 0954a6b3266ab0320e45bdac6e1c387a1972d985 docs: Graphiti functional check, analysis and provenance (Subtask 16)
abfd5030210987fab3774a26471f956e7f933ea9 d12f7d5f2b756ea04bd687d9881999e299f78067 fix: review fixes for native Graphiti and the harness (Subtask 16)
a836d69404cc0b5942de342cbf388a7bf876c308 e39376c147474aca76361fb2b8d554f5faa7f34e fix: count a V2 agent's backend calls in a v1 agent-managed trial (Subtask 16)
c3f5adebf9e9d70fcde9d25bf8394881e0607a75 b7ac2d27f34b5aedba6e6d378316f2393681648f docs: pilot_v1 Graphiti provenance names the usage fix (Subtask 16)
3a6bf983beff0ae0d0f7850329d978d6d3ff9e74 319f597a19ca9cd884086814e019c13590adfcea docs: Graphiti benchmark v2 smoke, analysis and provenance (Subtask 16)
6a29089837fd78d150e26c6b0331f2ee9be9c6c7 0a7d5edc1d97cfc751ec56f32aef7af331ae8ee6 test: pin the Graphiti rules the mutation run found unpinned (Subtask 16)
b8f82e2952f196f7b4a4c0f1e0c559cb665729a7 f1a75612b244c8d234b7f77042e9c4c0676b0af1 docs: the Graphiti functional analysis predates the entity column (Subtask 16)
7f554d2d1a15890b3194d5fe58e36e7d2dfef64a 277546c3305bcd32c7a2b77873f7bd5cc6a3dc42 feat(benchmark): Amendment 6, v2 k 30 with native consumers at k 10 (Subtask 17, Decision 1)
e2d4b1f98c380f27753e4f2a4c98c3122a0f73c7 7428e42c41f2065e7d26e4f39e3cd25bd3c4d516 feat(native): native Graphiti uses only the facts it holds true now (Subtask 17, Decision 2)
2b9a776239b708d0c8658bc31c9c09673ba915a3 e5d2ef1e85a202bf0b709054768690f24a2ca646 feat(security): no key value in harness logs or test reports (Subtask 17, Decision 3)
e8af5e817e30d6a7a7a352a4908338a5370e568c 067bb8743811b89d5d9d6b4416804f8016a67a15 feat(security): key fragments and the standard streams redacted in the harness (Subtask 17)
f74b1b9ee00f261d2a3877536a2e7f5466713208 558bbe40e9b387892869747b567f1bb392997c36 feat(benchmark): block size in every v2 analysis table (Subtask 17)
61ef393c6159d0c912b718e817973461b64fcf43 49d3c9d1090a6bb289a23fd98bc67252f9e7acd8 docs: Subtask 17's re-verification runs, analysis and provenance
56f05739e0b2934d1f5df8566f82292f83a5527a 4877e502e79e89218d51a608c4ddab15d0444d18 feat(memory): A-MEM agentic-notes backend with native and kernel conditions
1d7d99f7cd65069d7499b880b720e4f8a452e4be 1b3e6b992477b965da8e11b138aca5cf96a4d65d fix(benchmark): review fixes for the A-MEM harness and redaction (Subtask 17)
f6d2646739687f6a49b393ba16b2301b6bd61684 3229bcb54461f1022888d2e606f7aa053994fed0 docs(results): the A-MEM functional check's record; s17's analysis regenerated (Subtask 17)
a83cf8e1fec42afb09ed8b81ad87165f21010a62 00343a17c599491aeb6cefb23b7a60f5462c1ef9 fix(benchmark): say per table what the block columns average (Subtask 17)
33bd09394a6f6020160c2fad16cc5988c4d17b66 984109fb841bb6b1e072ad4944620e328a1e93af docs(results): s17's and f17's analyses regenerated with the per-table note (Subtask 17)
28fe5840283cae3d0a3a5a115958fbf73e53a462 4aa3fd7cda738e33b02561e7a47b0a4db73197f0 docs(results): the A-MEM pilot_v1 and benchmark v2 smokes' records (Subtask 17)
062d12cd0851134f2a0feb6c867869c9af25e39d 4f43239b617fc5d7d62f0830756c0b4ebdc72a47 test: pin the rules Subtask 17's mutation run found unpinned
a8991290a2eb25e0779359aa72a29df456d1cc3d 4b91cc50a3644eceff3df201b032054c53a60593 fix(tests): load_env copies the NEO4J_* lines only (AIOS known issue 51)
d876f0fb80708362da5c198acd5cf5f00707e393 8d418da33a164fd1d88b2af55d68c7e8d21d3dfd feat(benchmark): agent-count, concurrency, and faulty-agent stress dimensions; event-driven scheduler
8ef6d6f85701c15c55c433c5f1d46c178322784d d0ab31cd9cc872fa6413517104e35d1ebe9d326c fix(benchmark): Subtask 18 review: wrong-user rows, uncovered writes, probe timing
4279ce6b1bb69ac0274e9864787219e6c65c91c8 c2adc76c8808b9505e6e32f2eb7cbcf23c4ab12f feat(benchmark): the stress report checks what must hold (Subtask 18)
060cb9d5c2eb929c0d27790d70e08f0e0ac45876 14070835ca0f9fc8bb7d8548685983f0a65692c0 docs(results): Subtask 18's scheduler check, functional check and smoke records
7a149ab353e672929d24e2040829322713676868 29274523cffedaadc94371e41c2e40eb26ddb082 fix(benchmark): Subtask 18 write-up review: the report's counts and checks
0e459fee3e65135748c4da1c109a8f4e93498549 491fb68b0e88336272cc36dc2f8d1deaaafa521a test(benchmark): Subtask 18 mutation run: pin the stress rules the reports depend on
251d0ab7616644986134ec9eeca5350cd73b0cec 0658077f25df76360da895ed6153b62a6bedc41d fix(benchmark): a flood copy no longer excuses a write that stored nothing
b8b0f9bb835e0accf99cfa24c5135dc692d28354 458dae6107b1478c870be174d28f5a227fde3179 feat(benchmark): Amendment 9: a Mem0 write that stored nothing is a lost memory
440e705bd1167c24d1fc2b094e32b4ade88d9ec7 0622f8cae5dffcff4b2a8051748e3f3db91b6256 feat(memory): unified kernel ablation switches with pre-registered per-component predictions
bb7e8456649fe5c291945800d6de3072b56d8278 697416f7f295ca0e663397e5deb0982459f55e35 fix(benchmark): Subtask 19 code review: scoped forgets, v1's Mem0 rule, the report
6c4c3dbb3d24620f33505d24adf57f6caf344276 b61e113bec6e7102252a70f156f41d7649812895 docs(results): Subtask 19's functional check and smoke records
17b4cb94e91d3450cd06ebbba85031c23bc0deb5 1e2d3833ac116e52e8841e80a2a477f523247062 docs(results): s19 provenance: the guard dropped 12 rows 46 times
8953e2897cc958aa6db52f710cb36470112c15e3 5c7d8b0e3a5079a8f4f9ca159ec32b3fd8af7f71 docs(benchmark): confirmed()'s docstring: a constant difference has a zero-width interval
7d19bf48b63ab558a791ca32a8ff4c1d2b74e445 0c787e87c0e43da312688e2a721db95eb0079ad6 test(benchmark): Subtask 19 mutation run: the report reproduces f19b and s19; main()'s pre-flight ablation
26d2bc5f7dd52ccf26d6ad493d97f22ecf205aa9 d58116d6187e7b262af2e451712c5c04767c5bed feat(benchmark): judge reliability protocol, second judge, and judge-free decision probe
87e5aa00a42c05d0303e12faf43f39d37a16cd6e 9572fd58ee36b3be16ecf3978d40db8e9f021dd4 data(benchmark): users_v2 revision 4, the decision items (Amendment 10)
692319c34bd1c87396573e2072e987fc0457a09d 8cbb0cf9ec88582319e823054f6e6fe09f78fff7 fix(benchmark): Subtask 20 review: the judges' offset sign, decision turns' errors and cost
fae6ce18b581e0d816a16185db7ed542438d27c7 6420bc1d587c65618e0730e5a3ac00a47748e20f feat(benchmark): the decision probe's picks by option kind and letter
3716e0233b29e78c291ece63bc1cf7b1c8d8b659 ba06e7a9bcc3c8a70b4fb7d1349ab99d91660615 data(benchmark): Subtask 20's run records
6e912d1c3b54e89dbd68823642b0e9595c17a8ee 4b450c522925bc7675c080d115523d91a3203e1a test(benchmark): Subtask 20's mutation survivors
968029ad9b6fd910e29afb0c905e6bc16380e709 fdec3227b499b69b3a62c33d5fcc6698f4ceff35 data(benchmark): the primary judge's calibration, re-judge and the direction agreement
de12cbfcef3324ad710fdcffac323d2688aebea4 6ab33e47792f151b072fbcb77c97bdd4c27884ae data(benchmark): the decision check's Mem0 cells; its analysis over both backends
3b9c92324be6f46f1928e4ef06fb1a6943c397e2 80463d9de98147271ac2081912a601938979dc29 data(benchmark): Subtask 20's provenance, corrected on its closing check
1b64c3b44034e79e174f76c6e5e077b2a38d94f3 1fc73593618e4c607bd12371151197256b01d9ac feat(benchmark): the human-rating kit's protocol, sampler, page and analysis
2a095add210f833e6fef8601877b0e9583c76698 28c71db7e9810c8983f4c0f5cc1c77babf07d41b feat(benchmark): the human-rating kit's unit tests, written and unrun
1bc1bac705a3baf000e0d79c1497c25e95054df5 b2ab5f654192eb3aecf283eb25289cac0f050646 feat(benchmark): the human-rating protocol, read again as a reader
335c3f5413c52ac9dad64d0eda00c457e173dc72 91bdb288ecca85d6761c1cbf3f34250c9e0320af feat(benchmark): the human-rating kit after review, code and tests
9b3756cc7e933ec93ca23fc541b361ced5ac981e 945b018ba38d4caff766390d9f8bddd654d79cec feat(benchmark): the human-rating protocol after review
93cd6e16e80a518262dcf7405142182344d8d6ee 3dea2da4cb41377f46c6beabfa20c8a16dc029a2 feat(benchmark): the human-rating tests, an unused fixture dropped
573fd8375f61987c5a0ed21ef78be263bb50db55 b038457bae42ca9e886a630560c01b71ce34f7ab feat(benchmark): the human-rating sampler checks H only on a trial that ran
25b5072efe06a131103728499023012e49ce8727 63ab1f7cfebfe07680d09ae8951344defc039fd4 feat(benchmark): merge spec/human-rating-kit: the human-rating protocol, sampler, page and analysis
effe5bfafaed62b5fa69d4730f46de2a705212ea fdf2606a48522cb1fc30316b3c8dcc555f2b2865 fix(benchmark): the human-rating page after its first browser check: the hidden label, the scoring card's scroll, a null dimension
e0d044ef76e87d4e3c638dcc63711279e53ab4cb 63039ab40fb65bfea8e8f9aa29c0e25c7a82f34f feat(benchmark): every kernel trial runs in a kernel session unless --kernel-sessions off
f847abfc4d77c675f1c45f7e9fc5873189529124 43167dd8057a30c57208dcf9409843a50425aa0c feat(benchmark): G3 private_value_rows and G11 barrier timeouts, recorded per trial and reported per cell
0ac436cf6529be1482ce9e3f17b4fe3debf33537 421c5ae817a8e9702c15d54df5fd2275d6811b55 test(benchmark): unit tests open no real kernel session
f25cf15d5b6c428d4f80f91c050c67ffc4e80566 09eba424ef8af861232fa1b67516efb021a67a35 fix(benchmarks): G11's wait counts count each v2 read once, decision turns included
0dbd9cd9f1d3f023b575e3d82a3414c93a34450d efeac44d9834ca735f1e96ef8b74cb0b51f0fa92 test(benchmarks): pin G3's private rows and the kernel-sessions switch
ed5ea1e93e2d8ac740d70c17b9287512c98483d3 7e85fc626f4768cb6758b35ee7911b061aa4b5c4 test(benchmarks): pin the G3 reading's shared and recorded counts, v1 waits
3fb8b0c58e3ec91f89c238264d928ab9cf520dec 7e782308c7816783cad231574af57541c865888e refactor: the development stub is aios_stub, not aios
c9adbd4c39c5783e5c4674f20765ba76752b3841 9830d15ff4b9b7189d59ba6970f0558bfa494570 feat: import the kernel's memory library by name
d21d4d5e233ebcdece0f0209c7be82f7a79d7b7e 815d62fefa69466a4fbb1012ddea99294e426949 chore: pin the whole venv in requirements-lock.txt
7a58fe52a14f10cac3ecafcdc98fa9886d97331e 2958953a991a08df08a35c34ad1db2cc805914c1 feat: every results file records the Ollama version and model digests
8feacfb1503abccbbe51e3ec1021c7a6db875f30 809b1d673aa9ef3bf310439af24f50c55c42413f feat: the v2 pre-flight refuses a kernel of another library version
f37d90ea58a12be9c16848bd2bd22a85811ce9df e6b727e8e9c995d934a496795017a9f9a7edd529 feat: bench_v2_compare, two v2 runs compared probe by probe
df613d48e5637f3203e98702e04e6ddb25dfd2fc d79fa16dd30268b6b259da358d0d8f258b6ddbfb docs: the benchmark's setup, a run's provenance, and Ollama's answers
e574bc5b62b81c68951b893e9a0e7ee6e11ceea9 7b9f2d506a7951626fc997e57bd9c1272a5af0b8 fix: the checkout lookup's tests, from the 20d review
e31c051689e6cda9caed0b7321779941146c12e6 70a26611ea9b9fedfde54982f4d06aedbdc2c072 fix: local_models, from the 20d review
1096492a40f10dbeca12493f6c6eaeea90c8ffa2 9e28c12b3c6022b6ac91979e81bfbd84f88e47c4 fix: bench_v2_compare, from the 20d review
02234d298372f2710e1457707ff0a1d27291cebc ca86ce6577429c6387adfd36a3674e4d1b6c5379 docs: the README and the lock say what they hold, from the 20d review
b5b7094af46e24101ac9ecfbd9f646c2b585e654 4e910d406583b4f0ae72e4d9c6cface6b7d56e8d fix: bench_v2_compare and the lookup's tests, from the 20d verification
7083ff355a03b7136ea4a7e0fd93122ffc73d14e 1d57fbb08774a125e3f98d3a9f05d8922658eee6 test: fix the orchestrator tests' stale fakes
4015f7e3cc754b46793dd20cd192551ab8de5cf2 047a74195fbae3c6e5c3e7b04619f33002c2004f test: mark the remaining known failures, each with its reason
4c419e41ac5c1f2ab71621d9740ebcd3b643d941 2203fd1295a75831d7a10814fe8644eb9245b5d4 test: the suite on Linux, on a loaded machine and under CI's guard
543b2e4ef83513c70af10669bc6ad3319dbf18e7 155a68cf85b29d5be785a8294856c97dea856fc3 ci: integration tests on all four memory backends, AIOS pinned
14aadae1ab7c1996f0e94a5818ede1c82e333309 527ce7abe916e953d07a56d8eb4170ab10930eda test: the known failures and the guard fixture, from the 20d review
1990c75fcc30cbdfb64958d0b810b205954c9978 aa28d9372ea2bc10ca5e82947f3dae661eb5d2cc docs: the Tier 2 model's extraction check, for Ollama models
90e99f82af5c9036ec728cb4e229b183c6736442 ec41d6bbdc8ce284d08ab5d027eb3715aca8ecc3 ci: the key scan in a workflow of its own; review fixes
1813404c67ada53d44e22b45153576fac5ae5ab8 dd08ef56804c55b5637d73bd7e8b536f72530da3 test, ci: fixes from the verification pass
04624bb25c4f509c098a5fee5fdf6f89686f4d4f 663f705403415c2b24fcc72a360b913c7263370e ci: pin AIOS at 92e23a6
6bf6d3ed7c611dc2e8c06fc94787e98b7c7db9da 7ca6d78aa397d74b114104c1be63be9b359e0671 test: pin a server only one run recorded and a tags reply without a digest
b2c6878dfa7bdd980649a1865196790b0cdcb5d6 0aa6177d27cfd89d49b4c8a98516ace3c92d85df ci: pin AIOS at 048be2e
be68733f2794bf123cedfdf7953a023be1183319 efc99d6180a765a74df8b9a57af6622d49246d49 refactor: the writers' requests as data, and the reply parser, in modules with no SDK client
5ef40ce34f9c0501612039e45e51497a8430e818 756a46a1ec9559418bfaa006da38aeee4226f6ce refactor: the agent-managed assistants reach their model through _chat
020893d82677c841570f0a8c8b09eb795f72dea4 fd36b40aa7f9031188f0f1b4d36fae5b61121927 feat(langgraph): the memory library's shared layer and the three loci on LangGraph
e04e47256a4d7348d6b2db10100139a8986af717 8aa2aebe6df452c841173c40fdf9029c8c2df6ab feat(benchmarks): users_v1's 150-user schedule for the pre-registered extension
a24b5c83f308b8dad955aba3244ddabdba47f76a 776a7e8d414ad35dc3f3746997884ec349850a62 feat(benchmarks): the second runtime's analysis: the pre-registered rule and FC1 to FC11
2d0f2c054275d398a9749de461c4d4cba23816dc fb7e6500ca885f68b789078d10e66a75fcfc77d6 build: LangGraph pinned in the lock; a langgraph backend job
c9313c9dbeff72ba636731789db15f7411fbd13c 25068e75532e880160ef71a501f9e36c53e4e834 fix(langgraph): the review's findings in the layer, the sandbox probe, the agents' process and the cell
186f70a48c0e59886d774484862cd4a5218fdfd2 bdbdae9d59e0a61ee220a788f72dbc89389f777c fix(benchmarks): the analysis refuses an incomplete tree; FC9 on the report's columns; the reported measures
940ffc1cd4ec2e52cb33a0564f63298742849c9b f24b54c12b43e78f92e80ce741d662592202c558 fix(langgraph): the verification's findings: closed sessions refused, error answers fail the cell, the writer's report kept
8084b80897908d300fcf366be82b81c8d387956b 28e7c2e354f21b9e2c75b07735f651213e52f6d5 fix(benchmarks): a LangGraph writer's caught error fails its trial in the analysis
fd92236f63dac05c019383773957c41fcec7410d 53a6e0da7fe10e6399f5552248c393aeae5df6dd test: pin the mutation run's survivors in the LangGraph runtime and the analysis
339ee3985794015f17fde41876218bf497bfe954 6f0afc985b6d27ceecc53d53a8d0849622f98b87 fix(benchmarks): the orchestrator reads a LangGraph cell only from a pipeline that started one
44c0cca622ee39f8bc6cf4d40579155b1adcea58 7b95df3946b9c2d3b7f4a74a2d3c7470faea9a4c ci: pin AIOS at 9c25a6a
0cc002230d84d863659e6d9f20e9115935c63d88 18672efd523116314779b7eae81f2fab0c096227 test(langgraph): the sandbox test runs on Linux too: there it reports itself unavailable
8105aba3e738acde606b0f3435e0e071762a91bb d4672dadf0b1cdb0dbceebfe40eac88a867f7d46 feat(benchmarks): rejudge's second judge can score the grid's fixed subset only
0b565151d7cf5b52b7e5631887d4dfaf1f7792a0 e7661707927890b8026c6065bd2fa0de8c7c8bc7 chore: ignore the LangGraph cells' memory stores
0ab39ac350294aed8b1720076ae16c5766b97050 57be6ae2469c61ceca1f3e62d8ac07ad347ae921 fix(benchmarks): a judge of a subset is scored on the users it scored
3d64dbf49f80b3666cda60f5e36b49eca5867559 47dbe31bd44f1e8365e0ebb688a07dc10bece96e chore(ci): pin AIOS at Subtask 22's result
90c306148359adf29560de4f50daa28e8dde875f 79c6db08b642ef43b5342634a0dc8d9dd00ef0f5 feat(benchmarks): the LongMemEval converter and its manifest (Subtask 21, R4)
998c357818505a866ece47183fbc946090dcd56a 184a3328a95bb79ae145cb625472c997c131a44c feat(benchmarks): the LongMemEval schedule (Subtask 21, decision 9)
05d5aceba5e35ab79ed60fc9ea03871fd65d7695 9bd33da456bf21e08058c866109153f92023770b feat(benchmarks): the LongMemEval cells, judge and analysis (Subtask 21)
b6224e71044e46bc338307ae28ff3b1ff673fd4a d9838e8c72d4d958d903a6f1086d81131d61fd4c feat(benchmarks): the LongMemEval judge runs only with the user's approval
f5a46eeea2790cda245fb976745119ebaa476691 41c563cd3519368963fc4e36f76894ce4f96f933 feat(benchmarks): FC12's live judge-route check
d47005d49a9191f54c1809b2016101cfc8c163e3 01a929c36a2fef98917463d460e6a8b50796a1a7 fix(benchmarks): hold the client while a Claude batch's results stream
57d869e4492bb81f63f38238bf6513a3fc0b5c28 d65a07dc99d3dd22c982aa4e22ea6d798cdf9858 fix(benchmarks): the LongMemEval converter stores no empty user turn
3be810c1512b10ef55d073859264b35c3bc77489 f3bff499953ed127f8e9155c03096d824cc306e6 feat(benchmarks): the LongMemEval analysis at 240 (R3)
a31eb942b36e6644c01694ed061764228c440bc4 de6f3fefd7ff83d8930b747ec890a6447591e2e2 fix(benchmarks): refuse a missing label file; merge only scored with extension
101b088bda98148da70233dec6593cf9fd79121e 8b74a6b8cd0bda95edeb7ee97bfbc56eca9f4a48 feat(benchmarks): the sensitivity analysis beside the LongMemEval rule at 240
506ca7d63882a0c042ff88172659566b61e62146 c74f9fa684f712097b3f5a6dbde065ec52203fac fix(benchmarks): review fixes in the LongMemEval analysis and tests (Subtask 21)
a42ae1b18b32574c95e3bd6ca66510d813f4c14c 8a0a9909a0a4e2754ca5ef6407c9e00fa14d847b test(lme): pin the mutation run's survivors that move a reported number
b224b9599717eea8d5838aa0ecef523337702f56 4ef5ba8e483432ab713931e7f540f00f438b1ec9 chore(ci): pin AIOS at Subtask 21's result
06810680dccdfce5370fe29aadaa7745162a24c7 3a9c47905c140d40c67646b59ae3ebd4d8f7a177 test(lme): the label key is the recorded labels' key
9ea2b2717fc2d9f145ce8ea2ee7739a32f564a6c 7f36dcb697688bacb945adf9347771acb69e377f feat(benchmark): a user range, the extractor, A-MEM's notes, a ceiling
eaa63ac84172d8e332ffba322119bb32c75031f5 bf8b63a54415fc2123c8774485b52af3366d3423 feat(benchmark): the extractor test's cells, order, cost and rule
b0a398093265fb1ea86f94d00e2e7d556f72a3f1 c59678f30053693c77f636e15c5d31fa5cca1b5e fix(benchmark): the review of the extractor test
4289eb7dd70081dc040eb105c77269ab38bbae8c 5f4dcdabb77f0282cb3ee2a007edc3ffaecb1aeb fix(benchmark): the verify pass on the extractor test
771ea9c41c9f34fd0075c0af4e03fd8ca5cad9f3 34f2ac322b1bf3a9328097f69b1d1ee403fe6a7b fix(benchmark): a server that did not answer is no difference
0d07513525be7433b668cd4ef0ce459b5c4abe97 bd53a98ee3f2d9cb2ce36c2b82a47745953fc2ff ci: pin AIOS at 294e122
b029f66a142585cc69dff9def27402a68b509945 85aa917991c289a660f8172f7268b3053dd17f98 ci: pin AIOS at the close of Subtask 20c
c53a97f23e0c63d1cac014405d037ea88b630252 d6ccc6d5842acda7a3aea7d86c20bbfe9e4f906b feat(benchmark): the full grid's cells, v2's schedule, what a trial ran under
2190e0dddc038085d9e7c466023b6ba627a05d7e b088c33c81f33c78554ac4db2e0cbb0a52f1f72e feat(benchmark): the full grid's analyses and judge window
919170cb868918e5f854d1a9612f062f8bcad576 61194f65d12d4e3b930444bb69eab322185947fa fix(benchmark): the review of the grid's analyses and judge window
855fa06203d369643bbd1f472da3071f497c3ed1 30dc60b157b9b722dae619ceacd1f26d0d6a8f7a fix(benchmark): the verify pass on the judge window and served models
49ca3ab8f3d9a42fa71fda382d97421948e8e656 142b2be80fd3eb57e6b69c7968fafbb9de9f9860 fix(grid): a ledger line cut short is booked, not a crash
2ca0e6eb52ff9a42ba6fb582591e139c9713a595 38b2be7b155a16618251725a7f37515db6bb26b2 fix(grid): the report's table takes numpy bounds; pin what it reports
517b4a6bf59ae8dcb8b2e7358cdd7ca66c2662f4 028f2074106ce33aa44f2643c020cc9abced396a test(benchmark): the load mode's trials carry the machine's record
3c82cbe0afecc0ceff134a4a7e8524fb9867f54b 363f5d28578d4e954d21e4a04bba1cf615cfcb4a ci: pin AIOS at Subtask 23a's record
84b29aa683c8eec66b094ad0cf793eddad4fe39b 5a4bb4bdb4ab698ed77b55cbf82e2a3b1900a5c4 feat(grid): the cells whose races are timed run alone
2d4580fe980f8a8ecd435e3b42fb223657d99a81 69b167cc6b088e4641f6d7d96a42adc756898652 test(grid): the plan's user counts
ceffbcb9bb57d798ae727c97f47f0fcbae5de9f0 5083956de0357d4e975276583d56c08f420efe64 ci: pin AIOS at Subtask 23b's record
```

## Cerebrum: 29 tags

```text
9b18ed73f8efd883b54cba077f9e985575890bdc 0e9437afdbfe9195f95fa09a8e6914b475cf3bef neurips-subtask-01
f9e91630bc8ab5179ba1432aebfdbaf45cc3c5f7 8f6c685ab485aac7b839dd7befa37602fb36bd95 neurips-subtask-02
63de8534f5c9f6ce92797f23135b984edc9aa315 886c5197e7520a761a29d5683b749d613348361e neurips-subtask-03
7734234d04f6661e866bf03854bc4be642e54047 74cae95d9eb50bea027c2fc07893dc06b507f245 neurips-subtask-04
f9cf426ec7f7cabe71651aefa8b243bae89cf84f 91747ed2c43bbec038060c800cc7d5de55d2092d neurips-subtask-04b
2d2c8f076b9db3a2626547ef1a388708643de5e8 13b16f3cf43f5187676d0d39c48b65344cebe612 neurips-subtask-05
52330ff688f51e9ffbb5ebf986dc10dc9e9164c8 ffb0f027e7670018dc3f923befc34a42f6927446 neurips-subtask-06
16da0cb5f4a446116e12c454629100621be24a9a b36d6f7fcaa9b2294cc5b20e5a6eb4cc259fb15d neurips-subtask-07
d6dd2d94de8a69048a8e36bee7744f1881540c07 9a6b4ac92b42ba99effbf7d58cc1ab4c4b8aa195 neurips-subtask-08
5cf8b8826a50c310e948ffb6e17826aa44573434 70d928b5c84f39b024bb429c862d36ed543ec18c neurips-subtask-09
720a775a6b23db0eaa8d825ea5afbee48e08ac9c f4f34d389a4aead2e4f3f830656414db8c1263b3 neurips-subtask-09d
14b1c133a8c5d7ccdd7bcd2ffb968e2ff7f242eb d254b262aeb77a80c821c6d5149020940c357e83 neurips-subtask-10
d42212dd15217f0278f4831ffedaeae30e656988 b686a731837121db7b8693447e0ff34f09145745 neurips-subtask-11
c7db8e4c12e183f5f779e0f971186b0a4b035049 fbd7c4b13e6e04c19315fc2b3b5d10fda75a4ed6 neurips-subtask-14
c2f1ed3e1f4944797d9a45cc153133e2967c0d8e 1ce89896cb6bed0d7b20b3af48ef7306555d4302 neurips-subtask-15
b8f82e2952f196f7b4a4c0f1e0c559cb665729a7 f1a75612b244c8d234b7f77042e9c4c0676b0af1 neurips-subtask-16
062d12cd0851134f2a0feb6c867869c9af25e39d 4f43239b617fc5d7d62f0830756c0b4ebdc72a47 neurips-subtask-17
251d0ab7616644986134ec9eeca5350cd73b0cec 0658077f25df76360da895ed6153b62a6bedc41d neurips-subtask-18
7d19bf48b63ab558a791ca32a8ff4c1d2b74e445 0c787e87c0e43da312688e2a721db95eb0079ad6 neurips-subtask-19
3b9c92324be6f46f1928e4ef06fb1a6943c397e2 80463d9de98147271ac2081912a601938979dc29 neurips-subtask-20
ed5ea1e93e2d8ac740d70c17b9287512c98483d3 7e85fc626f4768cb6758b35ee7911b061aa4b5c4 neurips-subtask-20b
b029f66a142585cc69dff9def27402a68b509945 85aa917991c289a660f8172f7268b3053dd17f98 neurips-subtask-20c
06810680dccdfce5370fe29aadaa7745162a24c7 3a9c47905c140d40c67646b59ae3ebd4d8f7a177 neurips-subtask-21
57d869e4492bb81f63f38238bf6513a3fc0b5c28 d65a07dc99d3dd22c982aa4e22ea6d798cdf9858 neurips-subtask-21-code
3d64dbf49f80b3666cda60f5e36b49eca5867559 47dbe31bd44f1e8365e0ebb688a07dc10bece96e neurips-subtask-22
0cc002230d84d863659e6d9f20e9115935c63d88 18672efd523116314779b7eae81f2fab0c096227 neurips-subtask-22-code
3c82cbe0afecc0ceff134a4a7e8524fb9867f54b 363f5d28578d4e954d21e4a04bba1cf615cfcb4a neurips-subtask-23a
ceffbcb9bb57d798ae727c97f47f0fcbae5de9f0 5083956de0357d4e975276583d56c08f420efe64 neurips-subtask-23b
7fc576923beb5800d200968cbe62a91eee62f67e dc39a762d84afe061a5dd089999851ecba90afba pilot-v1-code
```
