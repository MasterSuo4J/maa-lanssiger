"""MaaFramework-only common blessing-menu ticket controls."""
from shared.evidence import capture, reference, checkpoint, protect, keep_recent, derived
import cv2,re,time
from maa.pipeline import JOCR,JTemplateMatch,JColorMatch

class TicketMenu:
    def __init__(self,nav,menu_template,menu_validator=None):
        self.nav=nav;self.menu_template=menu_template;self.menu_validator=menu_validator;self.proof=None
    def frame(self,label):
        stem='shared-ticket-'+label+'-'+str(time.monotonic_ns())
        image = capture(self.nav, stem)
        self.proof = reference(self.nav, image)
        return image
    def match(self,image,template,roi):
        d=self.nav.wait(self.nav.tasker.post_recognition('TemplateMatch',JTemplateMatch(template=[template],roi=roi,threshold=[.95]),image),'TicketTemplate').get()
        hits=list(d.nodes[0].recognition.filtered_results) if d and d.nodes and d.nodes[0].recognition.hit else []
        if len(hits)!=1:raise RuntimeError('ticket_menu_anchor_missing_or_ambiguous')
        return hits[0]
    def text(self,image,roi,scale):
        x,y,w,h=roi;im=derived(self.nav, cv2.resize(image[y:y+h,x:x+w],(w*scale,h*scale)), image, (x, y, (x + w)-(x), (y + h)-(y)))
        d=self.nav.wait(self.nav.tasker.post_recognition('OCR',JOCR(roi=[0,0,w*scale,h*scale],threshold=.8),im),'TicketInventory').get()
        return [h for h in d.nodes[0].recognition.filtered_results]
    def stock(self):
        values=[]
        for _ in range(2):
            image=self.frame('stock');button=self.orange(image);x,y,_,_=button.box
            label=''.join(h.text for h in sorted(self.text(image,[x+10,y-43,143,35],4),key=lambda h:h.box[0]))
            if not label.startswith('扫荡通行证'):raise RuntimeError('ticket_inventory_label_unreadable')
            numbers=[h.text for h in self.text(image,[x+90,y-43,63,35],6) if re.fullmatch(r'\d+',h.text)]
            if len(numbers)!=1:raise RuntimeError('ticket_inventory_number_unreadable')
            values.append(int(numbers[0]))
        if values[0]!=values[1]:raise RuntimeError('ticket_inventory_unstable')
        return values[0]
    def orange(self,image=None):
        image=self.frame('orange') if image is None else image
        if self.menu_template:self.match(image,self.menu_template,[550,300,500,145])
        elif self.menu_validator:self.menu_validator(image)
        else:raise RuntimeError('ticket_menu_context_missing')
        button=self.match(image,'shared/sweep_ticket.png',[750,625,240,85])
        d=self.nav.wait(self.nav.tasker.post_recognition('ColorMatch',JColorMatch(lower=[[0,90,100]],upper=[[40,255,255]],method=40,roi=tuple(button.box),count=1000,connected=False),image),'OrangeTicketButton').get()
        if not d.nodes[0].recognition.hit:raise RuntimeError('ticket_button_not_orange')
        return button
    def click(self):
        button=self.orange();self.nav.check_stop();self.nav.verify_environment()
        x,y,w,h=button.box;self.nav.wait(self.nav.controller.post_click(int(x+w/2),int(y+h/2)),'AuthorizedTicketSweep');time.sleep(.8)
