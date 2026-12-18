# Repository Coverage

[Full report](https://htmlpreview.github.io/?https://github.com/anzalks/synaptipy/blob/python-coverage-comment-action-data/htmlcov/index.html)

| Name                                                                |    Stmts |     Miss |   Cover |   Missing |
|-------------------------------------------------------------------- | -------: | -------: | ------: | --------: |
| src/synaptipy/\_\_init\_\_.py                                       |        5 |        0 |    100% |           |
| src/synaptipy/application/\_\_init\_\_.py                           |        1 |        0 |    100% |           |
| src/synaptipy/application/cli/\_\_init\_\_.py                       |        2 |        0 |    100% |           |
| src/synaptipy/application/cli/main.py                               |      110 |        5 |     95% |94, 111-114, 141 |
| src/synaptipy/application/controllers/\_\_init\_\_.py               |        6 |        0 |    100% |           |
| src/synaptipy/application/controllers/live\_analysis\_controller.py |       65 |        0 |    100% |           |
| src/synaptipy/application/data\_loader.py                           |       90 |        0 |    100% |           |
| src/synaptipy/application/gui/\_\_init\_\_.py                       |        1 |        0 |    100% |           |
| src/synaptipy/application/gui/analysis\_tabs/\_\_init\_\_.py        |        3 |        0 |    100% |           |
| src/synaptipy/application/gui/dialogs/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| src/synaptipy/application/gui/dialogs/plugin\_draft\_dialog.py      |       70 |        4 |     94% |     61-64 |
| src/synaptipy/application/gui/dialogs/protocol\_map\_dialog.py      |      170 |        1 |     99% |       153 |
| src/synaptipy/application/gui/explorer/\_\_init\_\_.py              |        2 |        0 |    100% |           |
| src/synaptipy/application/gui/explorer/toolbar.py                   |       80 |        0 |    100% |           |
| src/synaptipy/application/gui/widgets/\_\_init\_\_.py               |        0 |        0 |    100% |           |
| src/synaptipy/application/headless/\_\_init\_\_.py                  |       16 |        0 |    100% |           |
| src/synaptipy/application/headless/execution.py                     |      679 |       46 |     93% |82, 216-217, 254-255, 260-261, 272, 316-317, 331-332, 431, 481, 485, 492-493, 530, 597, 642-643, 738-739, 779, 813, 824, 854, 863-864, 874, 900, 905, 916, 971, 1025, 1030, 1033, 1035-1043, 1065-1066, 1202 |
| src/synaptipy/application/headless/loader.py                        |       62 |        2 |     97% |     34-35 |
| src/synaptipy/application/headless/plotting.py                      |      480 |       10 |     98% |433, 545, 631-632, 686-687, 689, 725-726, 762 |
| src/synaptipy/application/headless/preprocessing.py                 |      115 |        7 |     94% |71-72, 104, 115, 118, 168, 172 |
| src/synaptipy/application/headless/settings.py                      |      182 |       25 |     86% |76-80, 83, 150, 205, 212, 215-217, 226, 236-237, 243, 256-260, 275-277, 281 |
| src/synaptipy/application/headless/workspace.py                     |      799 |       55 |     93% |148-149, 169, 172, 175-181, 185, 219, 228, 235, 237, 244, 257, 270, 289, 301, 315, 394, 396-398, 425, 458-460, 493, 520, 524, 551, 566-567, 724-725, 728-730, 771-778, 821-822, 836, 963-964, 1142, 1471, 1628, 1657, 1693 |
| src/synaptipy/application/mcp/\_\_init\_\_.py                       |        3 |        0 |    100% |           |
| src/synaptipy/application/mcp/hygiene.py                            |       56 |        4 |     93% |22, 37, 85-86 |
| src/synaptipy/application/mcp/resources\_prompts.py                 |       60 |        0 |    100% |           |
| src/synaptipy/application/mcp/server.py                             |       59 |        0 |    100% |           |
| src/synaptipy/application/mcp/tools\_analysis.py                    |       84 |        3 |     96% |96-97, 112 |
| src/synaptipy/application/mcp/tools\_conditioning.py                |       46 |        0 |    100% |           |
| src/synaptipy/application/mcp/tools\_export.py                      |       35 |        0 |    100% |           |
| src/synaptipy/application/mcp/tools\_plugins.py                     |       67 |        4 |     94% |19-20, 100-101 |
| src/synaptipy/application/mcp/tools\_recording.py                   |       56 |        0 |    100% |           |
| src/synaptipy/application/plugin\_drafts/\_\_init\_\_.py            |        0 |        0 |    100% |           |
| src/synaptipy/application/plugin\_drafts/sandbox.py                 |       97 |        1 |     99% |       127 |
| src/synaptipy/application/plugin\_drafts/server.py                  |       72 |        4 |     94% |39-41, 204 |
| src/synaptipy/application/plugin\_drafts/store.py                   |       96 |       10 |     90% |26, 51, 54, 66, 87-89, 117-118, 139 |
| src/synaptipy/application/plugin\_drafts/worker.py                  |      257 |       15 |     94% |66, 88, 93, 95, 97, 100, 109, 113, 134, 168, 240, 279, 318, 328-329 |
| src/synaptipy/application/plugin\_manager.py                        |      340 |       84 |     75% |56-57, 104, 108-110, 113-116, 134-137, 142-147, 169-171, 181-190, 234-235, 263, 266-278, 328-330, 365-377, 411-412, 433-457, 490-491, 494, 506-508, 513-514, 538-539, 549-550, 604-606 |
| src/synaptipy/application/services/\_\_init\_\_.py                  |        0 |        0 |    100% |           |
| src/synaptipy/application/services/data\_loader\_service.py         |      119 |       19 |     84% |33, 143-144, 155-178 |
| src/synaptipy/application/services/methods\_generator.py            |       42 |        1 |     98% |        74 |
| src/synaptipy/application/services/parameter\_templates.py          |       61 |        4 |     93% | 33, 45-47 |
| src/synaptipy/application/session\_manager.py                       |      231 |        4 |     98% |45-46, 115-116 |
| src/synaptipy/core/\_\_init\_\_.py                                  |        2 |        0 |    100% |           |
| src/synaptipy/core/analysis/\_\_init\_\_.py                         |       17 |        0 |    100% |           |
| src/synaptipy/core/analysis/batch\_engine.py                        |     1512 |      143 |     91% |58-60, 72-73, 83-86, 163, 196, 229, 233, 244-245, 295, 304-305, 311, 319-325, 353, 355, 411, 418, 429-430, 457, 496, 498, 514, 520, 556, 560, 565, 570, 746-747, 750-752, 774-780, 1355-1365, 1367-1368, 1383-1396, 1458, 1464-1474, 1500, 1506, 1544, 1554, 1559, 1590, 1593-1595, 1660, 1674, 1739-1740, 1759, 1786, 1979-1980, 1982, 2030-2032, 2065-2066, 2076-2077, 2138, 2195, 2210, 2258-2260, 2290-2292, 2340-2342, 2373-2374, 2423-2424, 2504-2505, 2552-2554, 2644, 2677, 2679-2680, 2687, 2693, 2702-2703, 2726, 2780-2792, 2848-2850, 2982, 3027-3039, 3042-3054, 3062, 3067, 3073, 3075, 3087, 3092, 3094, 3098, 3113, 3115, 3149-3151, 3155-3156, 3161-3163, 3205, 3207, 3254, 3258, 3260 |
| src/synaptipy/core/analysis/contracts.py                            |       51 |        1 |     98% |        70 |
| src/synaptipy/core/analysis/cross\_file\_utils.py                   |      234 |        1 |     99% |       388 |
| src/synaptipy/core/analysis/epoch\_manager.py                       |      109 |        3 |     97% |54, 302, 308 |
| src/synaptipy/core/analysis/evoked\_responses.py                    |     1105 |       52 |     95% |308-310, 401-402, 500, 504, 550-552, 652-653, 662, 669, 794, 801-802, 805-828, 849-850, 1131, 1146, 1204, 1583, 1727, 1733, 1746, 1819-1821, 2168, 2302, 2308, 2351, 2357, 2359, 2384-2389, 3076, 3099 |
| src/synaptipy/core/analysis/firing\_dynamics.py                     |      338 |        7 |     98% |154-157, 750, 935-936 |
| src/synaptipy/core/analysis/ion\_channels/\_\_init\_\_.py           |        7 |        0 |    100% |           |
| src/synaptipy/core/analysis/ion\_channels/conditioning.py           |      197 |        6 |     97% |109, 127, 129, 156, 159-160 |
| src/synaptipy/core/analysis/ion\_channels/gating.py                 |      275 |        9 |     97% |41, 282, 318, 440, 453, 527, 546, 554, 620 |
| src/synaptipy/core/analysis/ion\_channels/kinetics.py               |      326 |       11 |     97% |39-40, 50, 96-97, 342, 376-377, 395-396, 555 |
| src/synaptipy/core/analysis/ion\_channels/models.py                 |      346 |        2 |     99% |  180, 397 |
| src/synaptipy/core/analysis/ion\_channels/registrations.py          |       33 |        0 |    100% |           |
| src/synaptipy/core/analysis/ion\_channels/unitary.py                |      320 |        7 |     98% |46-47, 56, 260, 414, 441-442 |
| src/synaptipy/core/analysis/passive\_properties.py                  |     1020 |       40 |     96% |59, 105, 126, 132, 161-162, 170-174, 179, 283, 388, 403, 510-514, 551, 928-932, 1050-1051, 1207, 1279, 1372, 1409-1410, 1944, 1947, 1960, 2308-2311 |
| src/synaptipy/core/analysis/preprocessing.py                        |      185 |        8 |     96% |221, 250, 253, 277-280, 284 |
| src/synaptipy/core/analysis/registry.py                             |      130 |        2 |     98% |   195-199 |
| src/synaptipy/core/analysis/single\_spike.py                        |      719 |       35 |     95% |204-205, 368, 372, 410, 708, 739, 783, 789, 824, 835, 841, 869, 999-1005, 1071, 1080-1082, 1089, 1151, 1157, 1406-1412, 1553-1555, 1583-1585, 1728 |
| src/synaptipy/core/analysis/synaptic\_events.py                     |     3342 |      188 |     94% |87, 387-388, 403, 406, 496, 514, 527, 548-549, 591, 596, 603, 683, 690, 704, 732, 745, 749, 766-773, 899, 923-926, 941, 1006, 1019, 1029, 1077, 1080, 1099, 1101, 1127, 1146, 1149, 1262-1271, 1287, 1321, 1408, 1473, 1627, 1646-1647, 1654, 1675, 1707, 1734, 1763, 1769, 1846-1852, 1873, 1904, 1968, 1972-1975, 2101, 2111-2116, 2118, 2137-2138, 2196, 2213, 2397-2398, 2507, 2619, 2643, 2690-2691, 2718, 2848-2849, 2870, 2962, 3001-3002, 3065, 3096-3097, 3123-3127, 3198, 3203, 3223, 3298, 3314, 3359, 3406, 3412-3413, 3422, 3425, 3539, 3553, 3588, 3826, 3967-3969, 4340, 4343-4367, 4533, 4580, 4619, 4663, 4733, 4784, 4814, 4890, 4952-4959, 4979, 4988, 5027, 5185-5188, 5325-5326, 5353-5354, 5372, 5375, 5385-5389, 5431-5443, 6068, 6075, 6096, 6134, 6201, 6224-6225, 6268, 6339-6341, 6389, 6607 |
| src/synaptipy/core/artifact\_subtraction.py                         |      690 |       52 |     92% |224, 229-236, 246, 258, 272, 279, 296, 325, 375, 380-381, 450-452, 474, 521, 524-527, 530, 544, 580, 592, 597, 601, 640, 714, 717, 719, 748-749, 781, 866-867, 880, 885, 891, 938, 959, 1034, 1039, 1045-1046, 1071 |
| src/synaptipy/core/averaging.py                                     |       43 |        1 |     98% |        48 |
| src/synaptipy/core/constants.py                                     |       15 |        0 |    100% |           |
| src/synaptipy/core/data\_model.py                                   |      317 |        7 |     98% |142, 144, 161-163, 298, 330 |
| src/synaptipy/core/error\_handler.py                                |       77 |        1 |     99% |       138 |
| src/synaptipy/core/processing\_pipeline.py                          |      240 |        6 |     98% |77, 82, 184, 230-231, 240 |
| src/synaptipy/core/protocols.py                                     |      198 |        2 |     99% |   317-318 |
| src/synaptipy/core/results.py                                       |      149 |        0 |    100% |           |
| src/synaptipy/core/signal\_processor.py                             |      479 |        7 |     99% |220-221, 231, 249, 259, 526, 536 |
| src/synaptipy/core/source\_interfaces.py                            |        2 |        0 |    100% |           |
| src/synaptipy/core/trial\_qc.py                                     |       32 |        1 |     97% |        47 |
| src/synaptipy/infrastructure/\_\_init\_\_.py                        |        1 |        0 |    100% |           |
| src/synaptipy/infrastructure/exporters/\_\_init\_\_.py              |        2 |        0 |    100% |           |
| src/synaptipy/infrastructure/exporters/csv\_exporter.py             |      637 |       26 |     96% |22-23, 68, 84, 104-105, 355, 364, 516, 519-520, 522, 981-983, 1001, 1065-1067, 1076, 1081, 1083, 1123-1125, 1144 |
| src/synaptipy/infrastructure/exporters/nwb\_exporter.py             |      738 |       48 |     93% |38-40, 71, 114-132, 372-373, 375, 393, 809-810, 895-896, 1047, 1066-1068, 1096, 1108-1109, 1223-1238, 1246-1247, 1415-1416, 1430, 1461-1462, 1482-1483, 1490-1493 |
| src/synaptipy/infrastructure/file\_readers/\_\_init\_\_.py          |        2 |        0 |    100% |           |
| src/synaptipy/infrastructure/file\_readers/abf\_reader.py           |        0 |        0 |    100% |           |
| src/synaptipy/infrastructure/file\_readers/format\_support.py       |       12 |        0 |    100% |           |
| src/synaptipy/infrastructure/file\_readers/heka\_reader.py          |      549 |       50 |     91% |166, 185-186, 196, 205, 262-267, 276-279, 283, 320, 377-380, 384, 414, 460, 466-467, 479, 485, 488, 499-500, 515, 539, 560, 563, 589, 605, 608, 610, 612, 623, 634-637, 639-640, 689, 692, 711, 713, 792 |
| src/synaptipy/infrastructure/file\_readers/neo\_adapter.py          |     1250 |      105 |     92% |62-63, 284, 307, 320-322, 424, 507, 553, 630, 734-737, 748-762, 792-793, 865-868, 893, 916, 919, 976-987, 1008, 1064, 1095, 1103-1104, 1114, 1116, 1213, 1263-1264, 1279, 1283, 1289, 1309, 1327, 1342, 1346, 1348, 1413-1414, 1440, 1458, 1527-1538, 1540-1541, 1550-1553, 1586, 1676-1677, 1760, 1940-1944, 1996-1999, 2074-2075, 2101, 2103-2104, 2109-2110, 2112-2113, 2115-2116, 2118, 2149-2155, 2164-2172 |
| src/synaptipy/infrastructure/file\_readers/neo\_source\_handle.py   |       85 |        8 |     91% |48-49, 62-63, 114-115, 120-121 |
| src/synaptipy/infrastructure/neo\_patches.py                        |      161 |        7 |     96% |79-80, 93-94, 135-139, 201 |
| src/synaptipy/shared/\_\_init\_\_.py                                |       16 |        0 |    100% |           |
| src/synaptipy/shared/constants.py                                   |       11 |        0 |    100% |           |
| src/synaptipy/shared/cursor\_manager.py                             |      257 |       22 |     91% |55-56, 76, 79, 126-132, 201, 203, 207, 219, 240, 245, 249, 259, 272, 286-287 |
| src/synaptipy/shared/data\_cache.py                                 |      276 |       14 |     95% |38-39, 45, 48-49, 102, 150, 279, 288, 296, 301-302, 306, 311 |
| src/synaptipy/shared/error\_handling.py                             |       22 |        0 |    100% |           |
| src/synaptipy/shared/logging\_config.py                             |       88 |        4 |     95% |121-122, 153-154 |
| src/synaptipy/shared/scroll\_settings.py                            |       53 |        1 |     98% |        93 |
| src/synaptipy/shared/utils.py                                       |       84 |        6 |     93% |     80-85 |
| src/synaptipy/shared/xlsx\_exporter.py                              |       97 |        7 |     93% |73, 80-81, 95-96, 115, 117 |
| src/synaptipy/templates/\_\_init\_\_.py                             |        0 |        0 |    100% |           |
| src/synaptipy/templates/plugin\_template.py                         |       13 |        0 |    100% |           |
| **TOTAL**                                                           | **21583** | **1198** | **94%** |           |


## Setup coverage badge

Below are examples of the badges you can use in your main branch `README` file.

### Direct image

[![Coverage badge](https://raw.githubusercontent.com/anzalks/synaptipy/python-coverage-comment-action-data/badge.svg)](https://htmlpreview.github.io/?https://github.com/anzalks/synaptipy/blob/python-coverage-comment-action-data/htmlcov/index.html)

This is the one to use if your repository is private or if you don't want to customize anything.

### [Shields.io](https://shields.io) Json Endpoint

[![Coverage badge](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/anzalks/synaptipy/python-coverage-comment-action-data/endpoint.json)](https://htmlpreview.github.io/?https://github.com/anzalks/synaptipy/blob/python-coverage-comment-action-data/htmlcov/index.html)

Using this one will allow you to [customize](https://shields.io/endpoint) the look of your badge.
It won't work with private repositories. It won't be refreshed more than once per five minutes.

### [Shields.io](https://shields.io) Dynamic Badge

[![Coverage badge](https://img.shields.io/badge/dynamic/json?color=brightgreen&label=coverage&query=%24.message&url=https%3A%2F%2Fraw.githubusercontent.com%2Fanzalks%2Fsynaptipy%2Fpython-coverage-comment-action-data%2Fendpoint.json)](https://htmlpreview.github.io/?https://github.com/anzalks/synaptipy/blob/python-coverage-comment-action-data/htmlcov/index.html)

This one will always be the same color. It won't work for private repos. I'm not even sure why we included it.

## What is that?

This branch is part of the
[python-coverage-comment-action](https://github.com/marketplace/actions/python-coverage-comment)
GitHub Action. All the files in this branch are automatically generated and may be
overwritten at any moment.