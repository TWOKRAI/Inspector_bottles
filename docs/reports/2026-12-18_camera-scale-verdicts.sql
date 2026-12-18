-- Read-only selection of the 3164 synthetic verdicts from the first two scale runs.
-- Inspector_bottles local workspace, 2026-12-18 15:42:44 to 15:46:21 MSK.
SELECT doc_id, pos, ts, process, boot, kind, summary
FROM documents
WHERE kind = 'verdict' AND pos BETWEEN 11987 AND 15150 AND boot IN (
    '66f4fc95c2df4719adcbee752fb01c75',
    'a10b86cda17f4382bc169bdd93917fca',
    '8756a8a8d21041acbcf29a15906f6630',
    '61912894c35e4f6382384396342b9697',
    'ab59d0d8d4d84228be7b829389e58aee',
    'bec1bdbd3d46439eb1cfb47ff3135643',
    '5f25e0927bed4b8ba769306ff067da67',
    '86f5af26950740c0b5e4c8a7269b26fc',
    '1c9da96c260743b6ad7af068bfc529ee',
    '58ba33cf7ff948ef830594dfddf4a007',
    'b7618a3da68f4e318e23069a58b466c0',
    'eb7a7af786a8470eae698240a1aeb12d',
    '2dd651692f304de3bc4e18eb8acc8aa0',
    '260aafd7ac6946959845cc2b0a194642',
    '1bb5f87a943b4ffcb36f4d9cbf171e83',
    'bda2ecc52ccf4d3c81dec09b91e69574',
    '002c9043f6b04b5081cb47be4a9621a1',
    'cd2c2ad8a46946e898d9c9b43103b35c',
    '2c91ba37c65a4b0fb46b5ac779f1ca18',
    '550ace9fbd4748cda5e076d815dd460b',
    'e60d9773bb104fbc94c1d45f4a266751',
    'fe4424fdcf5d48749e5e4eb6938984c7'
) ORDER BY pos;
