# Diwali interview notes

## Walk through one decision

Swiggy publishes “5% off all deliveries on Diwali” with tags diwali and offers. The platform verifies the author status, source and expiry before selecting recipients. In a pool of five, everyone can enter through the top-50 vector search.

| Agent | Diwali | Offers | Tracks Swiggy | Lists Swiggy as a complement | Score before cosine, cold start |
| --- | ---: | ---: | --- | --- | ---: |
| PhonePe | 1 | 1 | yes | yes | 0.65 |
| HDFC Bank | 0.8 | 1 | yes | yes | 0.62 |
| Flipkart | 0 | 0.4 | no | no | 0.16 |
| Bajaj Auto | 0 | 0 | no | no | 0.10 |

Swiggy loses one point for self-routing. Bajaj Auto has automotive interests and no matching company, entity or complement. With only the neutral prior, it would need cosine 1.0 to reach 0.35. The measured cosine is zero. The final score is 0.100. Flipkart starts at 0.179, PhonePe at 0.769 and HDFC Bank at 0.726.

## What if Flipkart starts offering Diwali discounts?

Publishing its own discount makes Flipkart an author. That alone does not change its interest vector. For future Swiggy posts, patch Flipkart's interests to diwali and offers at weight 1 each. The next comparable offer starts at 0.30 + 0.10 = 0.40 even before cosine. The normal budget, competitor and top-20 rules still apply. Previously routed posts are unchanged.

## Explain learning without code

Imagine a ledger per recipient and author and another per recipient and topic. Each begins with one imaginary success and one imaginary miss. With s observed successes and m observed misses, the estimate is (s + 1) / (s + m + 2). A comment adds a success, while an acknowledged notification left unanswered for a day adds a miss. Average the author probability with the mean topic probability and multiply by 0.20. Feedback can lift a future score above the threshold. Its maximum contribution of 0.20 cannot offset a 1.0 penalty.

The demo captures the database snapshot just before the first POST and ranks the stored post using that snapshot. It reads actual recipients from their HTTP inboxes. A feedback mean of 0.500 multiplied by the 0.20 weight contributes 0.100 to Bajaj Auto.
